"""CLI for Multi-Agent Synthetic Workload & Telemetry Generation.

Generates realistic, reproducible agent executions and streams telemetry
through Redis Streams -> StreamConsumer -> TelemetryIngestionService -> PostgreSQL.

Usage:
    python scripts/seed_synthetic_workload.py --seed 42 --executions 100 --dry-run
    python scripts/seed_synthetic_workload.py --seed 42 --executions 20 --run-id smoke-1
    python scripts/seed_synthetic_workload.py --cleanup-run-id smoke-1
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.db.session import AsyncSessionLocal  # noqa: E402
from app.services.agents.multi_agent_simulator import (  # noqa: E402
    MultiAgentSimulator,
    compute_logical_digest,
)
from app.services.agents.synthetic_run_manager import SyntheticRunManager  # noqa: E402
from app.services.agents.workload_scheduler import WorkloadScheduler  # noqa: E402
from app.services.telemetry.stream_consumer import StreamConsumer  # noqa: E402
from app.services.telemetry.stream_producer import StreamProducer  # noqa: E402


def _parse_iso_utc(raw: str) -> datetime:
    """Parse an ISO-8601 date/datetime string into timezone-aware UTC."""
    dt = datetime.fromisoformat(raw)
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def validate_args(args: argparse.Namespace) -> None:
    """Validate CLI arguments before performing any writes."""
    if args.cleanup_run_id is not None:
        if not args.cleanup_run_id.strip():
            raise ValueError("--cleanup-run-id must be non-empty")
        return

    if args.executions < 1:
        raise ValueError("--executions must be >= 1")
    if args.batch_size < 1:
        raise ValueError("--batch-size must be >= 1")

    start_dt = _parse_iso_utc(args.start_date) if args.start_date else None
    end_dt = _parse_iso_utc(args.end_date) if args.end_date else None
    if start_dt and end_dt and end_dt <= start_dt:
        raise ValueError("--end-date must be strictly after --start-date")


async def _run(args: argparse.Namespace) -> int:
    """Execute dry-run, live batched seeding, or explicit run cleanup."""
    validate_args(args)

    if args.cleanup_run_id:
        if AsyncSessionLocal is None:
            print("ERROR: Database session is not initialized.", file=sys.stderr)
            return 1
        import redis.asyncio as aioredis

        from app.core.config import settings

        r_client = aioredis.from_url(settings.redis_url, decode_responses=True, encoding="utf-8")
        try:
            async with AsyncSessionLocal() as db:
                res = await SyntheticRunManager.cleanup_synthetic_run(
                    db, args.cleanup_run_id, redis_client=r_client
                )
        finally:
            await r_client.aclose()
        print(
            json.dumps(
                {
                    "action": "cleanup",
                    "run_id": res.run_id,
                    "deleted_telemetry_events": res.deleted_telemetry_events,
                    "deleted_executions": res.deleted_executions,
                    "deleted_agents": res.deleted_agents,
                },
                indent=2,
            )
        )
        return 0

    run_id = args.run_id.strip() if args.run_id else f"run-{uuid.uuid4().hex[:8]}"
    end_dt = (
        _parse_iso_utc(args.end_date)
        if args.end_date
        else datetime(2026, 11, 30, 0, 0, 0, tzinfo=UTC)
    )
    start_dt = (
        _parse_iso_utc(args.start_date)
        if args.start_date
        else (end_dt - timedelta(days=21))
    )

    scheduler = WorkloadScheduler(seed=args.seed, start_date=start_dt, end_date=end_dt)
    simulator = MultiAgentSimulator()

    status_counts: Counter[str] = Counter()
    archetype_counts: Counter[str] = Counter()
    scenario_counts: Counter[str] = Counter()
    total_generated = 0
    total_telemetry_consumed = 0
    sample_digests: list[str] = []

    if args.dry_run:
        for batch in scheduler.iter_schedule(args.executions, batch_size=args.batch_size):
            for spec in batch:
                dummy_agent_id = uuid.uuid5(uuid.NAMESPACE_DNS, f"{run_id}:{spec.agent_key}")
                sim = simulator.simulate_from_spec(spec, agent_id=dummy_agent_id, dataset_run_id=run_id)
                total_generated += 1
                status_counts[sim.status] += 1
                archetype_counts[sim.archetype] += 1
                scenario_counts[sim.scenario] += 1
                if len(sample_digests) < 3:
                    sample_digests.append(compute_logical_digest(sim))

        print(
            json.dumps(
                {
                    "mode": "dry-run",
                    "run_id": run_id,
                    "seed": args.seed,
                    "executions_simulated": total_generated,
                    "status_distribution": dict(status_counts),
                    "archetype_distribution": dict(archetype_counts),
                    "scenario_distribution": dict(scenario_counts),
                    "sample_logical_digests": sample_digests,
                },
                indent=2,
            )
        )
        return 0

    if AsyncSessionLocal is None:
        print("ERROR: Database session is not initialized. Check DATABASE_URL.", file=sys.stderr)
        return 1

    producer = StreamProducer(stream_key=SyntheticRunManager.synthetic_stream_key(run_id))
    consumer = StreamConsumer(
        stream_key=SyntheticRunManager.synthetic_stream_key(run_id),
        group_name=SyntheticRunManager.synthetic_consumer_group(run_id),
    )
    try:
        async with AsyncSessionLocal() as db:
            agent_map = await SyntheticRunManager.ensure_synthetic_agents(
                db=db,
                run_id=run_id,
                seed=args.seed,
                base_created_at=start_dt - timedelta(days=1),
            )

            for batch in scheduler.iter_schedule(args.executions, batch_size=args.batch_size):
                sim_batch = [
                    simulator.simulate_from_spec(
                        spec,
                        agent_id=agent_map[spec.agent_key],
                        dataset_run_id=run_id,
                    )
                    for spec in batch
                ]
                persisted, consumed = await SyntheticRunManager.persist_and_stream_batch(
                    db=db,
                    executions=sim_batch,
                    producer=producer,
                    consumer=consumer,
                )
                total_generated += persisted
                total_telemetry_consumed += consumed
                for sim in sim_batch:
                    status_counts[sim.status] += 1
                    archetype_counts[sim.archetype] += 1
                    scenario_counts[sim.scenario] += 1
    finally:
        await producer.close()
        await consumer.close()

    print(
        json.dumps(
            {
                "mode": "live",
                "run_id": run_id,
                "seed": args.seed,
                "executions_persisted": total_generated,
                "telemetry_events_consumed": total_telemetry_consumed,
                "status_distribution": dict(status_counts),
                "archetype_distribution": dict(archetype_counts),
                "scenario_distribution": dict(scenario_counts),
            },
            indent=2,
        )
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Construct the CLI argument parser."""
    parser = argparse.ArgumentParser(description="Seed multi-agent synthetic workload and telemetry")
    parser.add_argument("--seed", type=int, default=42, help="Deterministic random seed")
    parser.add_argument("--executions", type=int, default=100, help="Number of executions to generate")
    parser.add_argument("--start-date", default=None, help="ISO-8601 UTC start date")
    parser.add_argument("--end-date", default=None, help="ISO-8601 UTC end date")
    parser.add_argument("--batch-size", type=int, default=50, help="Micro-batch size")
    parser.add_argument("--run-id", default=None, help="Optional synthetic run identifier")
    parser.add_argument("--dry-run", action="store_true", help="Simulate without DB/Redis writes")
    parser.add_argument(
        "--cleanup-run-id",
        default=None,
        help="Transactionally delete all records belonging to the specified synthetic run_id",
    )
    return parser


def main() -> int:
    """CLI entrypoint."""
    parser = build_parser()
    args = parser.parse_args()
    try:
        return asyncio.run(_run(args))
    except ValueError as exc:
        print(f"Validation error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

