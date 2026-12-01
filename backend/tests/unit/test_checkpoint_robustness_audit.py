"""Unit tests for in-flight checkpoint robustness, ablation, and calibration audit."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from xgboost import XGBClassifier

from app.ml.checkpoints.checkpoint_contract import CHECKPOINT_FEATURE_COLUMNS, TARGET_COLUMN
from app.ml.evaluation.checkpoint_robustness_audit import (
    CheckpointRobustnessAudit,
    build_checkpoint_ablation_subsets,
    compute_calibration_diagnostics,
    select_fpr_budget_thresholds,
)


def _make_synthetic_dataset_and_baseline(tmp_path: Path) -> tuple[Path, Path, dict[str, str]]:
    rng = np.random.default_rng(7)
    ds_dir = tmp_path / "checkpoints_v2"
    base_dir = tmp_path / "checkpoint_baseline_v1"
    ds_dir.mkdir(parents=True, exist_ok=True)
    base_dir.mkdir(parents=True, exist_ok=True)

    feature_cols = list(CHECKPOINT_FEATURE_COLUMNS)
    regime_map: dict[str, str] = {}

    for split_name, day_offset in (("train", 0), ("val", 100), ("test", 200)):
        rows: list[dict[str, object]] = []
        for i in range(24):
            exec_id = f"{split_name}-exec-{i:04d}"
            regime_map[exec_id] = ["normal", "degraded", "recovery", "incident"][i % 4]
            y = 1 if (i % 4 == 0) else 0
            status = "failed" if y == 1 else "succeeded"
            started_ts = pd.Timestamp("2026-10-01T00:00:00Z") + pd.Timedelta(
                days=day_offset, hours=i
            )
            completed_ts = started_ts + pd.Timedelta(minutes=10)
            for policy, step_num, offset_min in (
                ("early_step_2", 2, 2),
                ("mid_50pct", 4, 5),
            ):
                ckpt_ts = started_ts + pd.Timedelta(minutes=offset_min)
                row: dict[str, object] = {
                    "checkpoint_id": f"{exec_id}:{policy}",
                    "execution_id": exec_id,
                    "agent_id": f"agent-{i % 3}",
                    "checkpoint_policy": policy,
                    "checkpoint_step": step_num,
                    "checkpoint_time": ckpt_ts.isoformat(),
                    "execution_started_at": started_ts.isoformat(),
                    "completed_at": completed_ts.isoformat(),
                    "status": status,
                    "lead_time_ms": int((completed_ts - ckpt_ts).total_seconds() * 1000),
                    "archetype": "react" if i % 2 == 0 else "langgraph",
                    "scenario": "tool_timeout" if y == 1 else "normal_success",
                }
                for fcol in feature_cols:
                    val = float(rng.uniform(0.0, 1.0))
                    if y == 1 and fcol in ("tool_failure_count_so_far", "error_events_so_far"):
                        val += 2.0
                    row[fcol] = round(val, 4)
                row[TARGET_COLUMN] = y
                rows.append(row)
        pd.DataFrame(rows).to_csv(ds_dir / f"{split_name}.csv", index=False)

    (ds_dir / "manifest.json").write_text(
        json.dumps(
            {
                "dataset_version": "2.0.0-test",
                "dataset_sha256": "test-sha",
                "features": [{"name": c} for c in feature_cols],
            }
        ),
        encoding="utf-8",
    )

    tr_df = pd.read_csv(ds_dir / "train.csv")
    xgb = XGBClassifier(
        n_estimators=20,
        max_depth=3,
        learning_rate=0.1,
        tree_method="hist",
        device="cpu",
        random_state=42,
    )
    xgb.fit(tr_df[feature_cols], tr_df[TARGET_COLUMN].to_numpy(dtype=np.int64))
    xgb_path = base_dir / "xgboost_model.joblib"
    joblib.dump(xgb, xgb_path)
    xgb_sha = hashlib.sha256(xgb_path.read_bytes()).hexdigest()
    (base_dir / "experiment_manifest.json").write_text(
        json.dumps({"models": {"xgboost": {"sha256": xgb_sha, "selected_threshold": 0.48}}}),
        encoding="utf-8",
    )
    return ds_dir, base_dir, regime_map


def test_ablation_subsets_preserve_contract_and_counts() -> None:
    subsets = build_checkpoint_ablation_subsets()
    assert list(subsets.keys()) == [
        "A_full_24",
        "B_no_recent_failure_rate_1h",
        "C_no_historical_proxies",
        "D_no_tool_failure_timeout_counts",
        "E_no_hist_and_agent_context",
    ]
    assert len(subsets["A_full_24"]) == 24
    assert len(subsets["B_no_recent_failure_rate_1h"]) == 23
    assert len(subsets["C_no_historical_proxies"]) == 21
    assert len(subsets["D_no_tool_failure_timeout_counts"]) == 22
    assert len(subsets["E_no_hist_and_agent_context"]) == 18


def test_fpr_budget_thresholds_and_calibration_bins() -> None:
    y_val = np.array([0] * 90 + [1] * 10)
    y_proba = np.linspace(0.05, 0.95, 100)
    policies = select_fpr_budget_thresholds(y_val, y_proba)
    assert set(policies.keys()) == {
        "val_fpr_le_1pct",
        "val_fpr_le_2pct",
        "val_fpr_le_5pct",
        "val_fpr_le_10pct",
    }
    assert policies["val_fpr_le_5pct"]["feasible"] is True
    assert policies["val_fpr_le_5pct"]["fpr"] <= 0.05

    cal = compute_calibration_diagnostics(y_val, y_proba, n_bins=10)
    assert len(cal["reliability_bins"]) == 10
    assert 0.0 <= cal["brier_score"] <= 1.0
    assert 0.0 <= cal["expected_calibration_error"] <= 1.0


def test_checkpoint_robustness_audit_end_to_end(tmp_path: Path) -> None:
    ds_dir, base_dir, regime_map = _make_synthetic_dataset_and_baseline(tmp_path)
    out_dir = tmp_path / "checkpoint_robustness_v1"

    artifacts = CheckpointRobustnessAudit.run_audit(
        dataset_dir=ds_dir,
        baseline_dir=base_dir,
        output_dir=out_dir,
        regime_map=regime_map,
        seed=42,
        shap_sample_size=20,
    )

    expected = [
        "ablation_metrics.json",
        "regime_level_metrics.json",
        "scenario_archetype_metrics.json",
        "threshold_fpr_analysis.json",
        "calibration_analysis.json",
        "drift_analysis.json",
        "shap_comparison.json",
        "recommendations.json",
        "experiment_manifest.json",
    ]
    for fname in expected:
        assert (out_dir / fname).exists(), f"Missing {fname}"
        assert fname in artifacts

    assert set(artifacts["regime_level_metrics.json"]["baseline_A_full_24"]["test"].keys()) == {
        "normal",
        "degraded",
        "recovery",
        "incident",
    }

