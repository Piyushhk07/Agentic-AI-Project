"""Unit tests for Task 1.4.3 Baseline ML Training, Evaluation, and SHAP Pipeline.

Covers:
- Leakage prevention (execution_id overlap, temporal boundary overlap, feature contract)
- End-to-end reproducibility with identical seed
- Artifact persistence and reloadability (joblib)
- IsolationForest label-free training & SHAP output structure
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import pytest

from app.ml.dataset_contract import FEATURE_COLUMNS, TARGET_COLUMN
from app.ml.training.baseline_trainer import BaselineTrainingPipeline, load_and_verify_splits


def _create_synthetic_split_dir(base_dir: Path, n_train: int = 30, n_val: int = 10, n_test: int = 10) -> Path:
    """Create minimal valid train/val/test CSVs and manifest.json for unit testing."""
    base_dir.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(123)
    t0 = datetime(2026, 11, 1, 0, 0, 0, tzinfo=UTC)

    def _make_df(prefix: str, count: int, start_hour: int) -> pd.DataFrame:
        rows = []
        for i in range(count):
            pred = t0 + timedelta(hours=start_hour + i)
            comp = pred + timedelta(minutes=10)
            y = 1 if (i % 4 == 0) else 0
            row = {
                "execution_id": f"{prefix}-{i:03d}",
                "agent_id": "agent-0",
                "task_id": f"task-{prefix}-{i}",
                "prediction_time": pred.isoformat(),
                "status": "failed" if y == 1 else "succeeded",
                "completed_at": comp.isoformat(),
                "duration_ms": 600000.0,
                TARGET_COLUMN: y,
            }
            for col in FEATURE_COLUMNS:
                if col == "recent_failure_rate_1h":
                    row[col] = float(0.6 if y == 1 else 0.1)
                elif col in ("agent_type_code", "hour_of_day_utc", "day_of_week_utc"):
                    row[col] = int(i % 5)
                else:
                    row[col] = float(round(rng.uniform(0.0, 1.0), 4))
            rows.append(row)
        return pd.DataFrame(rows)

    train_df = _make_df("tr", n_train, 0)
    val_df = _make_df("va", n_val, n_train + 5)
    test_df = _make_df("te", n_test, n_train + n_val + 10)

    train_df.to_csv(base_dir / "train.csv", index=False)
    val_df.to_csv(base_dir / "val.csv", index=False)
    test_df.to_csv(base_dir / "test.csv", index=False)
    (base_dir / "manifest.json").write_text(
        json.dumps(
            {
                "dataset_version": "test-1.0",
                "dataset_sha256": "abc123",
                "provenance": {"dataset_run_id": "unit-test-run"},
            }
        ),
        encoding="utf-8",
    )
    return base_dir


class TestBaselineLeakageGuards:
    """Tests for strict split and temporal leakage enforcement."""

    def test_rejects_execution_id_overlap(self, tmp_path: Path) -> None:
        ds_dir = _create_synthetic_split_dir(tmp_path / "ds")
        val_df = pd.read_csv(ds_dir / "val.csv")
        train_df = pd.read_csv(ds_dir / "train.csv")
        val_df.loc[0, "execution_id"] = train_df.loc[0, "execution_id"]
        val_df.to_csv(ds_dir / "val.csv", index=False)

        with pytest.raises(ValueError, match="execution_id overlap"):
            load_and_verify_splits(ds_dir)

    def test_rejects_temporal_completion_overlap(self, tmp_path: Path) -> None:
        ds_dir = _create_synthetic_split_dir(tmp_path / "ds")
        train_df = pd.read_csv(ds_dir / "train.csv")
        val_df = pd.read_csv(ds_dir / "val.csv")
        # Force train row to complete AFTER val begins
        train_df.loc[0, "completed_at"] = val_df.loc[0, "prediction_time"]
        train_df.to_csv(ds_dir / "train.csv", index=False)

        with pytest.raises(ValueError, match="Temporal leakage"):
            load_and_verify_splits(ds_dir)


class TestBaselineReproducibilityAndArtifacts:
    """Tests for deterministic training, SHAP, and artifact reloading."""

    def test_repeated_runs_identical_and_artifacts_reloadable(self, tmp_path: Path) -> None:
        ds_dir = _create_synthetic_split_dir(tmp_path / "ds")
        out1 = tmp_path / "exp1"
        out2 = tmp_path / "exp2"

        r1 = BaselineTrainingPipeline.run_experiment(ds_dir, out1, seed=42, shap_sample_size=10)
        r2 = BaselineTrainingPipeline.run_experiment(ds_dir, out2, seed=42, shap_sample_size=10)

        assert r1["evaluation_report"]["xgboost"]["test_at_selected_threshold"] == (
            r2["evaluation_report"]["xgboost"]["test_at_selected_threshold"]
        )
        assert r1["evaluation_report"]["isolation_forest"]["test"] == (
            r2["evaluation_report"]["isolation_forest"]["test"]
        )
        assert r1["experiment_manifest"]["feature_columns"] == list(FEATURE_COLUMNS)
        assert len(r1["shap_summary"]["global_importance"]) == len(FEATURE_COLUMNS)

        # Reload artifacts and verify predictions work
        xgb_loaded = joblib.load(out1 / "xgboost_model.joblib")
        iso_loaded = joblib.load(out1 / "isolation_forest.joblib")
        dummy_loaded = joblib.load(out1 / "dummy_classifier.joblib")

        splits = load_and_verify_splits(ds_dir)
        assert xgb_loaded.predict_proba(splits.X_test).shape == (len(splits.X_test), 2)
        assert iso_loaded.decision_function(splits.X_test).shape == (len(splits.X_test),)
        assert dummy_loaded.predict_proba(splits.X_test).shape == (len(splits.X_test), 2)

