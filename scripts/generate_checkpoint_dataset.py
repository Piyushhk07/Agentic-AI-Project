"""CLI script to generate and validate the in-flight checkpoint ML dataset.

Usage:
    python scripts/generate_checkpoint_dataset.py \
        --dataset-run-id synth-v2-20261130 \
        --output-dir ml/datasets/checkpoints_v1 \
        --start-time 2026-10-31T00:00:00Z \
        --end-time 2026-11-30T00:00:00Z
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.db.session import AsyncSessionLocal  # noqa: E402
from app.ml.checkpoints.checkpoint_contract import (  # noqa: E402
    CHECKPOINT_DATASET_VERSION,
    MIN_HORIZON_MS,
)
from app.ml.checkpoints.checkpoint_dataset_builder import CheckpointDatasetBuilder  # noqa: E402


async def _run(args: argparse.Namespace) -> int:
    if AsyncSessionLocal is None:
        print("ERROR: Database session not initialized.", file=sys.stderr)
        return 1

    start_time = datetime.fromisoformat(args.start_time).astimezone(UTC) if args.start_time else None
    end_time = datetime.fromisoformat(args.end_time).astimezone(UTC) if args.end_time else None
    extraction_cutoff = (
        datetime.fromisoformat(args.extraction_cutoff).astimezone(UTC)
        if args.extraction_cutoff
        else end_time
    )

    async with AsyncSessionLocal() as db:
        agents, executions, steps, tool_calls, telemetry = (
            await CheckpointDatasetBuilder.load_records_from_db(
                db=db,
                start_time=start_time,
                end_time=end_time,
                lookback_days=args.lookback_days,
                max_executions=args.max_executions,
                dataset_run_id=args.dataset_run_id,
            )
        )

    result = CheckpointDatasetBuilder.build_and_export(
        agents=agents,
        executions=executions,
        steps=steps,
        tool_calls=tool_calls,
        telemetry_events=telemetry,
        output_dir=Path(args.output_dir),
        lookback_days=args.lookback_days,
        min_horizon_ms=args.min_horizon_ms,
        extraction_cutoff_time=extraction_cutoff,
        start_time=start_time,
        end_time=end_time,
        seed=args.seed,
        dataset_version=args.version,
        dataset_run_id=args.dataset_run_id,
    )

    print(f"Checkpoint dataset exported to: {result.output_dir}")
    print(json.dumps(result.quality_report.model_dump(), indent=2))
    print("SPLITS:", json.dumps(result.split_result.split_summary, indent=2))
    print("PURGED:", result.split_result.purged_summary)
    return 0 if result.quality_report.is_valid else 2


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate in-flight checkpoint ML dataset")
    parser.add_argument("--output-dir", default="ml/datasets/checkpoints_v1")
    parser.add_argument("--version", default=CHECKPOINT_DATASET_VERSION)
    parser.add_argument("--lookback-days", type=int, default=30)
    parser.add_argument("--min-horizon-ms", type=int, default=MIN_HORIZON_MS)
    parser.add_argument("--max-executions", type=int, default=50000)
    parser.add_argument("--seed", type=int, default=20261130)
    parser.add_argument("--start-time", default=None)
    parser.add_argument("--end-time", default=None)
    parser.add_argument("--extraction-cutoff", default=None)
    parser.add_argument("--dataset-run-id", default=None)
    args = parser.parse_args()
    try:
        return asyncio.run(_run(args))
    except ValueError as exc:
        print(f"Validation error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

