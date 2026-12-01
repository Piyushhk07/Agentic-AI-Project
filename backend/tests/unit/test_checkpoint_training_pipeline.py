"""Unit tests for in-flight checkpoint training, evaluation, and drift pipeline."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from app.ml.checkpoints.checkpoint_contract import (
    CHECKPOINT_FEATURE_COLUMNS,
    CHECKPOINT_METADATA_COLUMNS,
    TARGET_COLUMN,
)
from app.ml.evaluation.checkpoint_evaluator import (
    aggregate_execution_level,
    analyze_split_drift,
    compute_checkpoint_metrics,
    evaluate_by_policy,
    evaluate_execution_level,
)
from app.ml.training.checkpoint_trainer import (
    CheckpointTrainingPipeline,
    load_and_verify_checkpoint_splits,
)


def _make_synthetic_checkpoint_dataset(tmp_path: Path, n_execs_per_split: int = 30) -> Path:
    """Create a minimal valid checkpoint dataset directory for unit testing."""
    rng = np.random.default_rng(123)
    ds_dir = tmp_path / "checkpoints_test"
    ds_dir.mkdir(parents=True, exist_ok=True)

    feature_cols = list(CHECKPOINT_FEATURE_COLUMNS)
    splits_meta = [
        ("train", 0),
        ("val", 100),
        ("test", 200),
    ]

    for split_name, day_offset in splits_meta:
        rows: list[dict[str, object]] = []
        for i in range(n_execs_per_split):
            exec_id = f"{split_name}-exec-{i:04d}"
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
                    base = float(rng.uniform(0.0, 1.0))
                    if y == 1 and fcol in ("tool_failure_count_so_far", "error_events_so_far"):
                        base += 2.0
                    row[fcol] = round(base, 4)
                row[TARGET_COLUMN] = y
                rows.append(row)

        pd.DataFrame(rows).to_csv(ds_dir / f"{split_name}.csv", index=False)

    manifest = {
        "dataset_version": "2.0.0-test",
        "dataset_sha256": "test-sha256",
        "provenance": {"dataset_run_id": "test-run"},
        "features": [{"name": col} for col in feature_cols],
    }
    (ds_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return ds_dir


def test_load_and_verify_excludes_metadata_and_keeps_24_features(tmp_path: Path) -> None:
    ds_dir = _make_synthetic_checkpoint_dataset(tmp_path)
    splits = load_and_verify_checkpoint_splits(ds_dir)

    assert list(splits.X_train.columns) == list(CHECKPOINT_FEATURE_COLUMNS)
    assert len(splits.X_train.columns) == 24
    for meta_col in CHECKPOINT_METADATA_COLUMNS:
        assert meta_col not in splits.X_train.columns
    assert TARGET_COLUMN not in splits.X_train.columns


def test_load_and_verify_rejects_cross_split_execution_overlap(tmp_path: Path) -> None:
    ds_dir = _make_synthetic_checkpoint_dataset(tmp_path)
    val_df = pd.read_csv(ds_dir / "val.csv")
    train_df = pd.read_csv(ds_dir / "train.csv")
    val_df.loc[0, "execution_id"] = train_df.loc[0, "execution_id"]
    val_df.to_csv(ds_dir / "val.csv", index=False)

    with pytest.raises(ValueError, match="execution_id overlap"):
        load_and_verify_checkpoint_splits(ds_dir)


def test_policy_and_execution_level_aggregation_metrics() -> None:
    df = pd.DataFrame(
        {
            "execution_id": ["e1", "e1", "e2", "e2", "e3", "e3"],
            "checkpoint_policy": [
                "early_step_2",
                "mid_50pct",
                "early_step_2",
                "mid_50pct",
                "early_step_2",
                "mid_50pct",
            ],
            "checkpoint_time": ["2026-11-01T00:01:00Z"] * 6,
            "completed_at": ["2026-11-01T00:05:00Z"] * 6,
            "lead_time_ms": [240000, 120000, 240000, 120000, 240000, 120000],
            TARGET_COLUMN: [1, 1, 0, 0, 0, 0],
        }
    )
    y_proba = np.array([0.8, 0.4, 0.6, 0.2, 0.1, 0.3])

    by_policy = evaluate_by_policy(df, y_proba, threshold=0.5)
    assert set(by_policy.keys()) == {"early_step_2", "mid_50pct"}
    assert by_policy["early_step_2"]["at_selected_threshold"]["confusion_matrix"]["tp"] == 1
    assert by_policy["early_step_2"]["at_selected_threshold"]["confusion_matrix"]["fp"] == 1

    agg = aggregate_execution_level(df, y_proba)
    assert len(agg) == 3
    assert agg.loc[agg["execution_id"] == "e1", "max_proba"].iloc[0] == pytest.approx(0.8)

    exec_eval = evaluate_execution_level(df, y_proba, threshold=0.5)
    at_sel = exec_eval["at_selected_threshold"]
    assert at_sel["execution_count"] == 3
    assert at_sel["confusion_matrix"] == {"tn": 1, "fp": 1, "fn": 0, "tp": 1}
    assert at_sel["false_alerts_per_100_executions"] == pytest.approx(33.33, abs=0.01)
    assert at_sel["tp_lead_time_seconds"]["median"] == pytest.approx(240.0)


def test_compute_checkpoint_metrics_and_drift() -> None:
    y_true = np.array([0, 0, 1, 1])
    y_proba = np.array([0.1, 0.6, 0.7, 0.9])
    m = compute_checkpoint_metrics(y_true, y_proba, threshold=0.5)
    assert m["confusion_matrix"] == {"tn": 1, "fp": 1, "fn": 0, "tp": 2}
    assert m["false_alerts_per_100_rows"] == 25.0

    tr = pd.DataFrame({"execution_id": ["e1", "e2"], "f1": [1.0, 2.0], TARGET_COLUMN: [0, 1]})
    va = pd.DataFrame({"execution_id": ["e3", "e4"], "f1": [1.5, 2.5], TARGET_COLUMN: [0, 1]})
    te = pd.DataFrame({"execution_id": ["e5", "e6"], "f1": [3.0, 4.0], TARGET_COLUMN: [1, 1]})
    drift = analyze_split_drift(tr, va, te, ["f1"])
    assert drift["target_prevalence_by_split"]["test"]["positive_ratio"] == 1.0
    assert drift["feature_drift_summary"][0]["feature"] == "f1"
    assert drift["feature_drift_summary"][0]["smd_test_vs_train"] > 0


def test_checkpoint_pipeline_reproducibility_and_artifacts(tmp_path: Path) -> None:
    ds_dir = _make_synthetic_checkpoint_dataset(tmp_path, n_execs_per_split=24)
    out1 = tmp_path / "exp1"
    out2 = tmp_path / "exp2"

    res1 = CheckpointTrainingPipeline.run_experiment(
        dataset_dir=ds_dir, output_dir=out1, seed=42, shap_sample_size=20
    )
    res2 = CheckpointTrainingPipeline.run_experiment(
        dataset_dir=ds_dir, output_dir=out2, seed=42, shap_sample_size=20
    )

    expected_files = [
        "dummy_classifier.joblib",
        "xgboost_model.joblib",
        "isolation_forest.joblib",
        "evaluation_report.json",
        "threshold_selection_report.json",
        "confusion_matrices.json",
        "feature_importance.json",
        "shap_summary.json",
        "split_drift_analysis.json",
        "experiment_manifest.json",
    ]
    for fname in expected_files:
        assert (out1 / fname).exists(), f"Missing artifact: {fname}"

    assert (
        res1["evaluation_report"]["xgboost"]["selected_threshold"]
        == res2["evaluation_report"]["xgboost"]["selected_threshold"]
    )
    assert (
        res1["evaluation_report"]["xgboost"]["test"]["overall_at_selected_threshold"]
        == res2["evaluation_report"]["xgboost"]["test"]["overall_at_selected_threshold"]
    )
    assert (
        res1["threshold_selection_report"]["selection_split"] == "validation_only"
    )

