"""CLI script to train and evaluate baseline ML models on a versioned dataset.

Usage:
    python scripts/train_baseline_models.py \
        --dataset-dir ml/datasets/v3 \
        --output-dir ml/experiments/baseline_v1 \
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
from app.ml.training.baseline_trainer import BaselineTrainingPipeline  # noqa: E402


async def _load_regime_map(execution_ids: list[str]) -> dict[str, str]:
    """Optionally load audit-only temporal regime metadata from PostgreSQL."""
    if AsyncSessionLocal is None or not execution_ids:
        return {}
    import uuid

    from sqlalchemy import select

    uuids = [uuid.UUID(eid) for eid in execution_ids]
    try:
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
    except Exception:
        return {}


def main() -> int:
    """Parse CLI arguments and run baseline model training and evaluation."""
    parser = argparse.ArgumentParser(description="Train and evaluate baseline ML models")
    parser.add_argument("--dataset-dir", default="ml/datasets/v3", help="Versioned dataset directory")
    parser.add_argument(
        "--output-dir", default="ml/experiments/baseline_v1", help="Experiment output directory"
    )
    parser.add_argument("--seed", type=int, default=42, help="Deterministic random seed")
    parser.add_argument(
        "--shap-sample-size", type=int, default=200, help="Max sample size for SHAP"
    )
    parser.add_argument(
        "--no-db-regime",
        action="store_true",
        help="Skip optional PostgreSQL regime lookup for evaluation breakdown",
    )
    args = parser.parse_args()

    dataset_dir = Path(args.dataset_dir)
    output_dir = Path(args.output_dir)

    regime_map: dict[str, str] = {}
    if not args.no_db_regime:
        import pandas as pd

        val_ids = pd.read_csv(dataset_dir / "val.csv")["execution_id"].astype(str).tolist()
        test_ids = pd.read_csv(dataset_dir / "test.csv")["execution_id"].astype(str).tolist()
        regime_map = asyncio.run(_load_regime_map(val_ids + test_ids))

    result = BaselineTrainingPipeline.run_experiment(
        dataset_dir=dataset_dir,
        output_dir=output_dir,
        seed=args.seed,
        shap_sample_size=args.shap_sample_size,
        regime_map=regime_map or None,
    )

    print(f"Experiment artifacts exported to: {output_dir}")
    print(json.dumps(result["evaluation_report"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

