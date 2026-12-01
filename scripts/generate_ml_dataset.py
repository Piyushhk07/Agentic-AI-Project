"""CLI script to generate and validate the ML dataset from PostgreSQL.

Usage:
    python scripts/generate_ml_dataset.py --output-dir ml/datasets/v1 --lookback-days 30
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

# Ensure backend package is importable when invoked from repo root
REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.db.session import AsyncSessionLocal  # noqa: E402
from app.ml.dataset_builder import DatasetBuilder  # noqa: E402
from app.ml.dataset_contract import DATASET_VERSION  # noqa: E402


async def _run(args: argparse.Namespace) -> int:
    """Load records from PostgreSQL and build/export the ML dataset."""
    if AsyncSessionLocal is None:
        print("ERROR: Database session is not initialized. Check DATABASE_URL.", file=sys.stderr)
        return 1

    start_time = datetime.fromisoformat(args.start_time).astimezone(UTC) if args.start_time else None
    end_time = datetime.fromisoformat(args.end_time).astimezone(UTC) if args.end_time else None

    async with AsyncSessionLocal() as db:
        agents, executions, tool_calls, telemetry_events = await DatasetBuilder.load_records_from_db(
            db=db,
            start_time=start_time,
            end_time=end_time,
            lookback_days=args.lookback_days,
            max_executions=args.max_executions,
            dataset_run_id=args.dataset_run_id,
        )

    output_dir = Path(args.output_dir)
    result = DatasetBuilder.build_and_export(
        agents=agents,
        executions=executions,
        tool_calls=tool_calls,
        telemetry_events=telemetry_events,
        output_dir=output_dir,
        lookback_days=args.lookback_days,
        start_time=start_time,
        end_time=end_time,
        seed=args.seed,
        dataset_version=args.version,
        dataset_run_id=args.dataset_run_id,
    )

    print(f"Dataset exported to: {result.output_dir}")
    print(json.dumps(result.quality_report.model_dump(), indent=2))
    return 0 if result.quality_report.is_valid else 2


def main() -> int:
    """Parse CLI arguments and run dataset generation."""
    parser = argparse.ArgumentParser(description="Generate reproducible ML dataset from PostgreSQL")
    parser.add_argument("--output-dir", default="ml/datasets/v1", help="Output directory")
    parser.add_argument("--version", default=DATASET_VERSION, help="Dataset version tag")
    parser.add_argument("--lookback-days", type=int, default=30, help="Historical lookback days")
    parser.add_argument("--max-executions", type=int, default=50000, help="Max executions to load")
    parser.add_argument("--seed", type=int, default=42, help="Seed recorded in manifest")
    parser.add_argument("--start-time", default=None, help="Optional ISO-8601 UTC start bound")
    parser.add_argument("--end-time", default=None, help="Optional ISO-8601 UTC end bound")
    parser.add_argument(
        "--dataset-run-id",
        default=None,
        help="Optional explicit synthetic dataset_run_id to isolate provenance",
    )
    args = parser.parse_args()
    try:
        return asyncio.run(_run(args))
    except ValueError as exc:
        print(f"Validation error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

