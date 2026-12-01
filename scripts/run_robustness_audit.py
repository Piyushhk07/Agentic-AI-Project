"""CLI script to run Task 1.4.3.1 Temporal Robustness, Ablation & Threshold Audit."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import select  # noqa: E402

from app.db.models.execution import Execution  # noqa: E402
from app.db.session import AsyncSessionLocal  # noqa: E402
from app.ml.evaluation.robustness_audit import RobustnessAuditRunner  # noqa: E402


async def _load_regime_map(execution_ids: list[str]) -> dict[str, str]:
    if AsyncSessionLocal is None or not execution_ids:
        return {}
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
        return {str(eid): str((outcome or {}).get("regime", "unknown")) for eid, outcome in rows}
    except Exception:
        return {}


def main() -> int:
    parser = argparse.ArgumentParser(description="Run ML temporal robustness & ablation audit")
    parser.add_argument("--dataset-dir", default="ml/datasets/v3")
    parser.add_argument("--baseline-dir", default="ml/experiments/baseline_v1")
    parser.add_argument("--output-dir", default="ml/experiments/robustness_v1")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    import pandas as pd

    ds_dir = Path(args.dataset_dir)
    val_ids = pd.read_csv(ds_dir / "val.csv")["execution_id"].astype(str).tolist()
    test_ids = pd.read_csv(ds_dir / "test.csv")["execution_id"].astype(str).tolist()
    regime_map = asyncio.run(_load_regime_map(val_ids + test_ids))

    res = RobustnessAuditRunner.run_audit(
        dataset_dir=ds_dir,
        baseline_dir=Path(args.baseline_dir),
        output_dir=Path(args.output_dir),
        seed=args.seed,
        regime_map=regime_map or None,
    )
    print(f"Robustness audit exported to: {args.output_dir}")
    print(json.dumps(res["report"]["feature_ablation_comparison"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

