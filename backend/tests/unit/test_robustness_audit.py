"""Unit tests for Task 1.4.3.1 Temporal Robustness, Ablation & Threshold Audit."""

from __future__ import annotations

from pathlib import Path

import numpy as np
from tests.unit.test_ml_training_pipeline import _create_synthetic_split_dir

from app.ml.dataset_contract import FEATURE_COLUMNS
from app.ml.evaluation.robustness_audit import (
    TEMPORAL_PROXY_GROUP,
    RobustnessAuditRunner,
    build_ablation_feature_subsets,
    select_threshold_policies_on_validation,
)
from app.ml.training.baseline_trainer import BaselineTrainingPipeline


class TestRobustnessAudit:
    """Tests for ablation subsets, validation-only threshold selection, and reproducibility."""

    def test_ablation_feature_subsets_preserve_canonical_contract(self) -> None:
        subsets = build_ablation_feature_subsets()
        assert subsets["full_25"] == list(FEATURE_COLUMNS)
        assert len(subsets["no_agent_age"]) == 24
        assert "agent_age_hours" not in subsets["no_agent_age"]
        assert len(subsets["no_age_no_hist_count"]) == 23
        assert "hist_exec_count" not in subsets["no_age_no_hist_count"]
        assert len(subsets["no_temporal_history_proxies"]) == len(FEATURE_COLUMNS) - len(
            TEMPORAL_PROXY_GROUP
        )
        assert set(subsets["no_temporal_history_proxies"]).isdisjoint(TEMPORAL_PROXY_GROUP)

    def test_threshold_policies_selected_on_validation_only(self) -> None:
        rng = np.random.default_rng(7)
        y_val = np.array([0] * 40 + [1] * 10)
        y_val_proba = np.concatenate([rng.uniform(0.05, 0.45, 40), rng.uniform(0.35, 0.90, 10)])

        policies = select_threshold_policies_on_validation(y_val, y_val_proba)
        assert set(policies.keys()) == {
            "max_f1",
            "max_recall_fpr_10",
            "max_recall_fpr_20",
            "max_recall_fpr_30",
            "max_precision_min_recall_50",
        }
        assert policies["max_recall_fpr_10"]["fpr"] <= 0.10 or not policies["max_recall_fpr_10"]["feasible"]
        assert policies["max_recall_fpr_20"]["fpr"] <= 0.20 or not policies["max_recall_fpr_20"]["feasible"]

    def test_robustness_audit_reproducible_and_preserves_splits(self, tmp_path: Path) -> None:
        ds_dir = _create_synthetic_split_dir(tmp_path / "ds", n_train=40, n_val=15, n_test=15)
        base_dir = tmp_path / "base"
        BaselineTrainingPipeline.run_experiment(ds_dir, base_dir, seed=42, shap_sample_size=10)

        out1 = tmp_path / "rob1"
        out2 = tmp_path / "rob2"
        r1 = RobustnessAuditRunner.run_audit(ds_dir, base_dir, out1, seed=42)
        r2 = RobustnessAuditRunner.run_audit(ds_dir, base_dir, out2, seed=42)

        assert r1["manifest"]["split_membership_hashes"] == r2["manifest"]["split_membership_hashes"]
        assert (
            r1["report"]["feature_ablation_comparison"]
            == r2["report"]["feature_ablation_comparison"]
        )
        assert (
            r1["report"]["threshold_policy_comparison"]
            == r2["report"]["threshold_policy_comparison"]
        )
