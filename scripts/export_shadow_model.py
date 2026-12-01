"""Export the validated Variant B (23-feature) XGBoost model and Platt calibrator.

Reproduces Variant B_no_recent_failure_rate_1h from
``ml/experiments/checkpoint_robustness_v1/ablation_metrics.json`` on
``ml/datasets/checkpoints_v2`` and fits Platt scaling strictly on the
validation split. Preserves all existing datasets and experiment artifacts.
"""

from __future__ import annotations

import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import joblib
import numpy as np
from sklearn.linear_model import LogisticRegression
from xgboost import XGBClassifier

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.ml.checkpoints.checkpoint_contract import (  # noqa: E402
    CHECKPOINT_FEATURE_COLUMNS,
    CHECKPOINT_FEATURE_SCHEMA_VERSION,
)
from app.ml.evaluation.checkpoint_evaluator import compute_checkpoint_metrics  # noqa: E402
from app.ml.evaluation.checkpoint_robustness_audit import (  # noqa: E402
    compute_calibration_diagnostics,
)
from app.ml.training.checkpoint_trainer import load_and_verify_checkpoint_splits  # noqa: E402


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    """Train Variant B + validation-only Platt calibrator and export bundle."""
    dataset_dir = REPO_ROOT / "ml" / "datasets" / "checkpoints_v2"
    robustness_dir = REPO_ROOT / "ml" / "experiments" / "checkpoint_robustness_v1"
    output_dir = REPO_ROOT / "ml" / "artifacts" / "shadow_checkpoint_v1"
    output_dir.mkdir(parents=True, exist_ok=True)

    ablation = json.loads((robustness_dir / "ablation_metrics.json").read_text(encoding="utf-8"))
    variant_b_meta = ablation["B_no_recent_failure_rate_1h"]
    cfg = variant_b_meta["best_config"]

    splits = load_and_verify_checkpoint_splits(dataset_dir)
    feature_cols = [c for c in CHECKPOINT_FEATURE_COLUMNS if c != "recent_failure_rate_1h"]
    assert len(feature_cols) == 23

    n_pos = int((splits.y_train == 1).sum())
    n_neg = int((splits.y_train == 0).sum())
    scale_pos_weight = round(n_neg / max(n_pos, 1), 4)

    xgb = XGBClassifier(
        n_estimators=cfg["n_estimators"],
        max_depth=cfg["max_depth"],
        learning_rate=cfg["learning_rate"],
        min_child_weight=cfg["min_child_weight"],
        subsample=0.8,
        colsample_bytree=0.8,
        scale_pos_weight=scale_pos_weight,
        eval_metric="aucpr",
        tree_method="hist",
        device="cpu",
        n_jobs=2,
        random_state=42,
    )
    xgb.fit(splits.X_train[feature_cols], splits.y_train)

    val_raw = xgb.predict_proba(splits.X_val[feature_cols])[:, 1]
    test_raw = xgb.predict_proba(splits.X_test[feature_cols])[:, 1]

    val_metrics = compute_checkpoint_metrics(splits.y_val, val_raw, threshold=0.58)
    test_metrics = compute_checkpoint_metrics(splits.y_test, test_raw, threshold=0.58)

    if val_metrics["pr_auc"] != variant_b_meta["val"]["overall"]["pr_auc"]:
        raise RuntimeError(
            f"Validation PR-AUC mismatch: {val_metrics['pr_auc']} vs "
            f"{variant_b_meta['val']['overall']['pr_auc']}"
        )

    # Fit Platt scaling strictly on validation raw probabilities
    platt = LogisticRegression(random_state=42)
    platt.fit(val_raw.reshape(-1, 1), splits.y_val)
    val_cal = platt.predict_proba(val_raw.reshape(-1, 1))[:, 1]
    test_cal = platt.predict_proba(test_raw.reshape(-1, 1))[:, 1]

    val_cal_diag = compute_calibration_diagnostics(splits.y_val, val_cal)
    test_cal_diag = compute_calibration_diagnostics(splits.y_test, test_cal)

    xgb_path = output_dir / "xgboost_variant_b.joblib"
    platt_path = output_dir / "platt_calibrator.joblib"
    joblib.dump(xgb, xgb_path)
    joblib.dump(platt, platt_path)

    manifest = {
        "model_version": "checkpoint-xgb-b-v1.0.0",
        "feature_schema_version": CHECKPOINT_FEATURE_SCHEMA_VERSION,
        "variant_name": "B_no_recent_failure_rate_1h",
        "excluded_features": ["recent_failure_rate_1h"],
        "feature_columns": feature_cols,
        "feature_count": len(feature_cols),
        "threshold": 0.58,
        "calibration_method": "platt_scaling_validation_only",
        "platt_coef": float(np.asarray(platt.coef_).ravel()[0]),
        "platt_intercept": float(np.asarray(platt.intercept_).ravel()[0]),
        "source_dataset_sha256": splits.manifest.get("dataset_sha256"),
        "source_experiment": "ml/experiments/checkpoint_robustness_v1",
        "created_at_utc": datetime.now(UTC).isoformat(),
        "artifacts": {
            "xgboost_model": {
                "filename": xgb_path.name,
                "sha256": _sha256(xgb_path),
                "params": {
                    **cfg,
                    "scale_pos_weight": scale_pos_weight,
                    "subsample": 0.8,
                    "colsample_bytree": 0.8,
                    "tree_method": "hist",
                    "device": "cpu",
                    "random_state": 42,
                },
            },
            "platt_calibrator": {
                "filename": platt_path.name,
                "sha256": _sha256(platt_path),
            },
        },
        "verification": {
            "val_pr_auc": val_metrics["pr_auc"],
            "test_pr_auc": test_metrics["pr_auc"],
            "val_cal_brier": val_cal_diag["brier_score"],
            "val_cal_ece": val_cal_diag["expected_calibration_error"],
            "test_cal_brier": test_cal_diag["brier_score"],
            "test_cal_ece": test_cal_diag["expected_calibration_error"],
        },
    }
    manifest_path = output_dir / "shadow_model_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(json.dumps(manifest, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

