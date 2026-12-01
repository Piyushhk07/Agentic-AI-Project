"""CLI script to run Task 1.4.4.2.1 checkpoint robustness & ablation audit.

Usage:
    python scripts/run_checkpoint_robustness_audit.py \
        --dataset-dir ml/datasets/checkpoints_v2 \
        --baseline-dir ml/experiments/checkpoint_baseline_v1 \
        --output-dir ml/experiments/checkpoint_robustness_v1 \
        --seed 42
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.db.models.execution import Execution  # noqa: E402
from app.db.session import AsyncSessionLocal  # noqa: E402
from app.ml.evaluation.checkpoint_robustness_audit import CheckpointRobustnessAudit  # noqa: E402


async def _load_regime_map(execution_ids: list[str]) -> dict[str, str]:
    """Load audit-only temporal regime metadata from PostgreSQL."""
    if AsyncSessionLocal is None or not execution_ids:
        return {}
    import uuid

    from sqlalchemy import select

    uuids = [uuid.UUID(eid) for eid in set(execution_ids)]
    async with AsyncSessionLocal() as db:
        rows = (
            await db.execute(
                select(Execution.execution_id, Execution.outcome).where(
                    Execution.execution_id.in_(uuids)
                )
            )
        ).all()
    return {
        str(eid): str((outcome or {}).get("regime", "unknown"))
        for eid, outcome in rows
    }


def main() -> int:
    """Parse CLI arguments and run the checkpoint robustness audit."""
    parser = argparse.ArgumentParser(
        description="Run in-flight checkpoint temporal robustness & ablation audit"
    )
    parser.add_argument("--dataset-dir", default="ml/datasets/checkpoints_v2")
    parser.add_argument("--baseline-dir", default="ml/experiments/checkpoint_baseline_v1")
    parser.add_argument("--output-dir", default="ml/experiments/checkpoint_robustness_v1")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--shap-sample-size", type=int, default=250)
    args = parser.parse_args()

    dataset_dir = Path(args.dataset_dir)
    baseline_dir = Path(args.baseline_dir)
    output_dir = Path(args.output_dir)

    import pandas as pd

    val_ids = pd.read_csv(dataset_dir / "val.csv")["execution_id"].astype(str).tolist()
    test_ids = pd.read_csv(dataset_dir / "test.csv")["execution_id"].astype(str).tolist()
    regime_map = asyncio.run(_load_regime_map(val_ids + test_ids))

    result = CheckpointRobustnessAudit.run_audit(
        dataset_dir=dataset_dir,
        baseline_dir=baseline_dir,
        output_dir=output_dir,
        regime_map=regime_map,
        seed=args.seed,
        shap_sample_size=args.shap_sample_size,
    )
    print(f"Checkpoint robustness audit artifacts exported to: {output_dir}")
    print(json.dumps(result["experiment_manifest.json"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

