"""In-Flight Checkpoint Baseline ML Training & Evaluation Pipeline.

Trains DummyClassifier, XGBoost (CPU-only), and IsolationForest (unsupervised)
on the validated 24-feature checkpoint dataset (e.g. ``ml/datasets/checkpoints_v2``).
"""

from __future__ import annotations

import hashlib
import json
import platform
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import version as pkg_version
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd
from sklearn.dummy import DummyClassifier
from sklearn.ensemble import IsolationForest
from xgboost import XGBClassifier

from app.ml.checkpoints.checkpoint_contract import (
    CHECKPOINT_FEATURE_COLUMNS,
    CHECKPOINT_POLICIES,
    TARGET_COLUMN,
    assert_no_checkpoint_leakage,
)
from app.ml.evaluation.checkpoint_evaluator import (
    analyze_split_drift,
    compute_checkpoint_metrics,
    evaluate_anomaly_execution_level,
    evaluate_by_policy,
    evaluate_execution_level,
    evaluate_subgroups,
)
from app.ml.evaluation.evaluator import (
    compute_anomaly_metrics,
    select_threshold_on_validation,
)
from app.ml.explainability.shap_explainer import compute_shap_explanations


@dataclass(frozen=True)
class CheckpointLoadedSplits:
    """Validated train/val/test checkpoint DataFrames and feature/target matrices."""

    train_df: pd.DataFrame
    val_df: pd.DataFrame
    test_df: pd.DataFrame
    X_train: pd.DataFrame
    y_train: np.ndarray
    X_val: pd.DataFrame
    y_val: np.ndarray
    X_test: pd.DataFrame
    y_test: np.ndarray
    manifest: dict[str, Any]


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_and_verify_checkpoint_splits(dataset_dir: Path) -> CheckpointLoadedSplits:
    """Load checkpoint split CSVs and enforce contract, grouping, and purging invariants."""
    manifest_path = dataset_dir / "manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"Missing manifest.json in {dataset_dir}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    train_df = pd.read_csv(dataset_dir / "train.csv")
    val_df = pd.read_csv(dataset_dir / "val.csv")
    test_df = pd.read_csv(dataset_dir / "test.csv")

    if len(train_df) == 0 or len(val_df) == 0 or len(test_df) == 0:
        raise ValueError("All splits (train, val, test) must be non-empty")

    # 1. Execution ID disjointness across splits
    train_ids = set(train_df["execution_id"].astype(str))
    val_ids = set(val_df["execution_id"].astype(str))
    test_ids = set(test_df["execution_id"].astype(str))
    if (train_ids & val_ids) or (train_ids & test_ids) or (val_ids & test_ids):
        raise ValueError("Leakage error: execution_id overlap detected across splits")

    # 2. Purged temporal boundaries
    val_min_start = pd.to_datetime(val_df["execution_started_at"], utc=True).min()
    test_min_start = pd.to_datetime(test_df["execution_started_at"], utc=True).min()
    train_max_comp = pd.to_datetime(train_df["completed_at"], utc=True).max()
    val_max_comp = pd.to_datetime(val_df["completed_at"], utc=True).max()

    if train_max_comp >= val_min_start:
        raise ValueError("Temporal leakage: train.completed_at >= val.execution_started_at")
    if val_max_comp >= test_min_start:
        raise ValueError("Temporal leakage: val.completed_at >= test.execution_started_at")

    # 3. 24-feature contract & leakage guard
    feature_cols = list(CHECKPOINT_FEATURE_COLUMNS)
    if len(feature_cols) != 24:
        raise ValueError(f"Expected 24 checkpoint features, got {len(feature_cols)}")
    assert_no_checkpoint_leakage(feature_cols)

    manifest_features = [f["name"] for f in manifest.get("features", [])]
    if manifest_features and manifest_features != feature_cols:
        raise ValueError("Manifest feature ordering does not match CHECKPOINT_FEATURE_COLUMNS")

    for split_name, sdf in (("train", train_df), ("val", val_df), ("test", test_df)):
        missing = [c for c in feature_cols if c not in sdf.columns]
        if missing:
            raise ValueError(f"Split '{split_name}' missing feature columns: {missing}")
        if TARGET_COLUMN not in sdf.columns:
            raise ValueError(f"Split '{split_name}' missing target column '{TARGET_COLUMN}'")
        if sdf[feature_cols].isna().any().any():
            raise ValueError(f"Split '{split_name}' contains NaN feature values")
        if np.isinf(sdf[feature_cols].to_numpy(dtype=np.float64)).any():
            raise ValueError(f"Split '{split_name}' contains infinite feature values")
        if not set(sdf[TARGET_COLUMN].unique()).issubset({0, 1}):
            raise ValueError(f"Split '{split_name}' contains invalid target values")

    return CheckpointLoadedSplits(
        train_df=train_df,
        val_df=val_df,
        test_df=test_df,
        X_train=train_df[feature_cols].copy(),
        y_train=train_df[TARGET_COLUMN].to_numpy(dtype=np.int64),
        X_val=val_df[feature_cols].copy(),
        y_val=val_df[TARGET_COLUMN].to_numpy(dtype=np.int64),
        X_test=test_df[feature_cols].copy(),
        y_test=test_df[TARGET_COLUMN].to_numpy(dtype=np.int64),
        manifest=manifest,
    )


def _evaluate_isolation_by_policy(
    split_df: pd.DataFrame,
    scores: np.ndarray,
    preds: np.ndarray,
) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for policy in CHECKPOINT_POLICIES:
        mask = (split_df["checkpoint_policy"] == policy).to_numpy()
        if not mask.any():
            continue
        y_sub = split_df.loc[mask, TARGET_COLUMN].to_numpy(dtype=np.int64)
        out[policy] = compute_anomaly_metrics(y_sub, scores[mask], preds[mask])
    return out


class CheckpointTrainingPipeline:
    """Reproducible CPU-first in-flight checkpoint training & evaluation pipeline."""

    @staticmethod
    def run_experiment(
        dataset_dir: Path,
        output_dir: Path,
        seed: int = 42,
        shap_sample_size: int = 250,
        regime_map: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Train DummyClassifier, XGBoost, and IsolationForest on checkpoint splits."""
        t_start = time.perf_counter()
        splits = load_and_verify_checkpoint_splits(dataset_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        feature_cols = list(CHECKPOINT_FEATURE_COLUMNS)

        # ------------------------------------------------------------------
        # 1. DummyClassifier Baseline
        # ------------------------------------------------------------------
        dummy_model = DummyClassifier(strategy="stratified", random_state=seed)
        dummy_model.fit(splits.X_train, splits.y_train)
        dummy_val_proba = dummy_model.predict_proba(splits.X_val)[:, 1]
        dummy_test_proba = dummy_model.predict_proba(splits.X_test)[:, 1]

        # ------------------------------------------------------------------
        # 2. XGBoost CPU Baseline (tuned on validation PR-AUC only)
        # ------------------------------------------------------------------
        n_pos = int((splits.y_train == 1).sum())
        n_neg = int((splits.y_train == 0).sum())
        scale_pos_weight = round(n_neg / max(n_pos, 1), 4)

        candidate_configs = [
            {"max_depth": 3, "learning_rate": 0.05, "n_estimators": 150, "min_child_weight": 3},
            {"max_depth": 4, "learning_rate": 0.05, "n_estimators": 150, "min_child_weight": 3},
            {"max_depth": 5, "learning_rate": 0.05, "n_estimators": 150, "min_child_weight": 5},
            {"max_depth": 3, "learning_rate": 0.10, "n_estimators": 120, "min_child_weight": 3},
            {"max_depth": 4, "learning_rate": 0.10, "n_estimators": 120, "min_child_weight": 3},
            {"max_depth": 5, "learning_rate": 0.10, "n_estimators": 120, "min_child_weight": 5},
        ]

        tuning_trials: list[dict[str, Any]] = []
        best_xgb: XGBClassifier | None = None
        best_cfg: dict[str, Any] = {}
        best_val_pr_auc = -1.0

        for cfg in candidate_configs:
            model = XGBClassifier(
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
                random_state=seed,
            )
            model.fit(splits.X_train, splits.y_train)
            val_proba = model.predict_proba(splits.X_val)[:, 1]
            val_m = compute_checkpoint_metrics(splits.y_val, val_proba, threshold=0.5)
            val_pr = float(val_m["pr_auc"] or 0.0)
            tuning_trials.append(
                {
                    "config": cfg,
                    "val_pr_auc": val_pr,
                    "val_roc_auc": val_m["roc_auc"],
                    "val_brier": val_m["brier_score"],
                }
            )
            if val_pr > best_val_pr_auc:
                best_val_pr_auc = val_pr
                best_xgb = model
                best_cfg = cfg

        assert best_xgb is not None
        xgb_val_proba = best_xgb.predict_proba(splits.X_val)[:, 1]
        xgb_test_proba = best_xgb.predict_proba(splits.X_test)[:, 1]

        # Threshold selection strictly on validation split
        selected_threshold, threshold_sweep = select_threshold_on_validation(
            splits.y_val, xgb_val_proba
        )

        # ------------------------------------------------------------------
        # 3. Isolation Forest (unsupervised on X_train ONLY, zero labels)
        # ------------------------------------------------------------------
        iso_model = IsolationForest(
            n_estimators=150,
            contamination="auto",
            max_samples="auto",
            random_state=seed,
            n_jobs=2,
        )
        iso_model.fit(splits.X_train)
        iso_val_scores = -iso_model.decision_function(splits.X_val)
        iso_val_preds = (iso_model.predict(splits.X_val) == -1).astype(int)
        iso_test_scores = -iso_model.decision_function(splits.X_test)
        iso_test_preds = (iso_model.predict(splits.X_test) == -1).astype(int)

        # ------------------------------------------------------------------
        # 4. Evaluation Reports (Checkpoint, Per-Policy, Execution, Subgroup)
        # ------------------------------------------------------------------
        evaluation_report: dict[str, Any] = {
            "dummy_classifier": {
                "strategy": "stratified",
                "val": {
                    "overall": compute_checkpoint_metrics(splits.y_val, dummy_val_proba, 0.5),
                    "by_policy": evaluate_by_policy(splits.val_df, dummy_val_proba, 0.5),
                    "execution_level": evaluate_execution_level(
                        splits.val_df, dummy_val_proba, 0.5
                    ),
                },
                "test": {
                    "overall": compute_checkpoint_metrics(splits.y_test, dummy_test_proba, 0.5),
                    "by_policy": evaluate_by_policy(splits.test_df, dummy_test_proba, 0.5),
                    "execution_level": evaluate_execution_level(
                        splits.test_df, dummy_test_proba, 0.5
                    ),
                },
            },
            "xgboost": {
                "best_config": best_cfg,
                "scale_pos_weight": scale_pos_weight,
                "selected_threshold": selected_threshold,
                "tuning_trials_on_val": tuning_trials,
                "val": {
                    "overall_at_selected_threshold": compute_checkpoint_metrics(
                        splits.y_val, xgb_val_proba, selected_threshold
                    ),
                    "overall_at_0_5": compute_checkpoint_metrics(
                        splits.y_val, xgb_val_proba, 0.5
                    ),
                    "by_policy": evaluate_by_policy(
                        splits.val_df, xgb_val_proba, selected_threshold
                    ),
                    "execution_level": evaluate_execution_level(
                        splits.val_df, xgb_val_proba, selected_threshold
                    ),
                    "subgroups": evaluate_subgroups(
                        splits.val_df, xgb_val_proba, selected_threshold, regime_map=regime_map
                    ),
                },
                "test": {
                    "overall_at_selected_threshold": compute_checkpoint_metrics(
                        splits.y_test, xgb_test_proba, selected_threshold
                    ),
                    "overall_at_0_5": compute_checkpoint_metrics(
                        splits.y_test, xgb_test_proba, 0.5
                    ),
                    "by_policy": evaluate_by_policy(
                        splits.test_df, xgb_test_proba, selected_threshold
                    ),
                    "execution_level": evaluate_execution_level(
                        splits.test_df, xgb_test_proba, selected_threshold
                    ),
                    "subgroups": evaluate_subgroups(
                        splits.test_df, xgb_test_proba, selected_threshold, regime_map=regime_map
                    ),
                },
            },
            "isolation_forest": {
                "note": (
                    "Unsupervised anomaly detection fit on X_train with zero target labels. "
                    "Anomaly scores measure statistical rarity, not supervised failure probability."
                ),
                "val": {
                    "overall": compute_anomaly_metrics(
                        splits.y_val, iso_val_scores, iso_val_preds
                    ),
                    "by_policy": _evaluate_isolation_by_policy(
                        splits.val_df, iso_val_scores, iso_val_preds
                    ),
                    "execution_level": evaluate_anomaly_execution_level(
                        splits.val_df, iso_val_scores, iso_val_preds
                    ),
                },
                "test": {
                    "overall": compute_anomaly_metrics(
                        splits.y_test, iso_test_scores, iso_test_preds
                    ),
                    "by_policy": _evaluate_isolation_by_policy(
                        splits.test_df, iso_test_scores, iso_test_preds
                    ),
                    "execution_level": evaluate_anomaly_execution_level(
                        splits.test_df, iso_test_scores, iso_test_preds
                    ),
                },
            },
        }

        threshold_selection_report = {
            "selection_split": "validation_only",
            "criterion": "Maximize validation checkpoint-level F1 (tie-break higher recall)",
            "selected_threshold": selected_threshold,
            "default_threshold": 0.5,
            "validation_sweep": threshold_sweep,
        }

        confusion_matrices = {
            "xgboost_val_selected": evaluation_report["xgboost"]["val"][
                "overall_at_selected_threshold"
            ]["confusion_matrix"],
            "xgboost_val_0_5": evaluation_report["xgboost"]["val"]["overall_at_0_5"][
                "confusion_matrix"
            ],
            "xgboost_test_selected": evaluation_report["xgboost"]["test"][
                "overall_at_selected_threshold"
            ]["confusion_matrix"],
            "xgboost_test_0_5": evaluation_report["xgboost"]["test"]["overall_at_0_5"][
                "confusion_matrix"
            ],
            "xgboost_test_exec_selected": evaluation_report["xgboost"]["test"]["execution_level"][
                "at_selected_threshold"
            ]["confusion_matrix"],
            "xgboost_test_exec_0_5": evaluation_report["xgboost"]["test"]["execution_level"][
                "at_0_5"
            ]["confusion_matrix"],
            "isolation_forest_test": evaluation_report["isolation_forest"]["test"]["overall"][
                "confusion_matrix"
            ],
            "dummy_test": evaluation_report["dummy_classifier"]["test"]["overall"][
                "confusion_matrix"
            ],
        }

        # ------------------------------------------------------------------
        # 5. Split Drift Analysis
        # ------------------------------------------------------------------
        split_drift_analysis = analyze_split_drift(
            splits.train_df, splits.val_df, splits.test_df, feature_cols
        )

        # ------------------------------------------------------------------
        # 6. Feature Importance & SHAP Explanations (Overall + Early vs Mid)
        # ------------------------------------------------------------------
        importances = best_xgb.feature_importances_
        feature_importance = {
            "model": "xgboost",
            "importance_type": "gain",
            "features": [
                {"feature": feature_cols[i], "importance": round(float(importances[i]), 6)}
                for i in np.argsort(-importances)
            ],
        }

        shap_overall = compute_shap_explanations(
            model=best_xgb,
            X_sample=splits.X_test,
            meta_sample=splits.test_df[["execution_id", "status"]],
            y_true=splits.y_test,
            y_proba=xgb_test_proba,
            threshold=selected_threshold,
            max_samples=shap_sample_size,
            seed=seed,
        )

        shap_by_policy: dict[str, Any] = {}
        for policy in CHECKPOINT_POLICIES:
            mask = (splits.test_df["checkpoint_policy"] == policy).to_numpy()
            if not mask.any():
                continue
            shap_by_policy[policy] = compute_shap_explanations(
                model=best_xgb,
                X_sample=splits.X_test.loc[mask].reset_index(drop=True),
                meta_sample=splits.test_df.loc[mask, ["execution_id", "status"]].reset_index(
                    drop=True
                ),
                y_true=splits.y_test[mask],
                y_proba=xgb_test_proba[mask],
                threshold=selected_threshold,
                max_samples=shap_sample_size,
                seed=seed,
            )

        shap_summary = {
            "overall_test": shap_overall,
            "by_policy_test": shap_by_policy,
        }

        # ------------------------------------------------------------------
        # 7. Persist Artifacts & Experiment Manifest
        # ------------------------------------------------------------------
        dummy_path = output_dir / "dummy_classifier.joblib"
        xgb_path = output_dir / "xgboost_model.joblib"
        iso_path = output_dir / "isolation_forest.joblib"

        joblib.dump(dummy_model, dummy_path)
        joblib.dump(best_xgb, xgb_path)
        joblib.dump(iso_model, iso_path)

        elapsed_s = round(time.perf_counter() - t_start, 3)

        experiment_manifest: dict[str, Any] = {
            "experiment_name": output_dir.name,
            "task": "1.4.4.2_in_flight_checkpoint_baseline",
            "created_at_utc": datetime.now(UTC).isoformat(),
            "seed": seed,
            "dataset_dir": str(dataset_dir),
            "dataset_version": splits.manifest.get("dataset_version"),
            "dataset_sha256": splits.manifest.get("dataset_sha256"),
            "dataset_run_id": splits.manifest.get("provenance", {}).get("dataset_run_id"),
            "feature_columns": feature_cols,
            "feature_count": len(feature_cols),
            "split_sizes": {
                "train_checkpoints": int(len(splits.y_train)),
                "val_checkpoints": int(len(splits.y_val)),
                "test_checkpoints": int(len(splits.y_test)),
                "train_executions": int(splits.train_df["execution_id"].nunique()),
                "val_executions": int(splits.val_df["execution_id"].nunique()),
                "test_executions": int(splits.test_df["execution_id"].nunique()),
            },
            "models": {
                "dummy_classifier": {
                    "artifact": dummy_path.name,
                    "sha256": _sha256_file(dummy_path),
                    "params": {"strategy": "stratified", "random_state": seed},
                },
                "xgboost": {
                    "artifact": xgb_path.name,
                    "sha256": _sha256_file(xgb_path),
                    "params": {
                        **best_cfg,
                        "subsample": 0.8,
                        "colsample_bytree": 0.8,
                        "scale_pos_weight": scale_pos_weight,
                        "tree_method": "hist",
                        "device": "cpu",
                        "n_jobs": 2,
                        "random_state": seed,
                    },
                    "selected_threshold": selected_threshold,
                },
                "isolation_forest": {
                    "artifact": iso_path.name,
                    "sha256": _sha256_file(iso_path),
                    "params": {
                        "n_estimators": 150,
                        "contamination": "auto",
                        "random_state": seed,
                        "n_jobs": 2,
                    },
                },
            },
            "environment": {
                "python": platform.python_version(),
                "numpy": pkg_version("numpy"),
                "pandas": pkg_version("pandas"),
                "scikit_learn": pkg_version("scikit-learn"),
                "xgboost": pkg_version("xgboost"),
                "shap": pkg_version("shap"),
                "joblib": pkg_version("joblib"),
            },
            "runtime_seconds": elapsed_s,
        }

        (output_dir / "evaluation_report.json").write_text(
            json.dumps(evaluation_report, indent=2), encoding="utf-8"
        )
        (output_dir / "threshold_selection_report.json").write_text(
            json.dumps(threshold_selection_report, indent=2), encoding="utf-8"
        )
        (output_dir / "confusion_matrices.json").write_text(
            json.dumps(confusion_matrices, indent=2), encoding="utf-8"
        )
        (output_dir / "feature_importance.json").write_text(
            json.dumps(feature_importance, indent=2), encoding="utf-8"
        )
        (output_dir / "shap_summary.json").write_text(
            json.dumps(shap_summary, indent=2), encoding="utf-8"
        )
        (output_dir / "split_drift_analysis.json").write_text(
            json.dumps(split_drift_analysis, indent=2), encoding="utf-8"
        )
        (output_dir / "experiment_manifest.json").write_text(
            json.dumps(experiment_manifest, indent=2), encoding="utf-8"
        )

        return {
            "evaluation_report": evaluation_report,
            "threshold_selection_report": threshold_selection_report,
            "confusion_matrices": confusion_matrices,
            "feature_importance": feature_importance,
            "shap_summary": shap_summary,
            "split_drift_analysis": split_drift_analysis,
            "experiment_manifest": experiment_manifest,
        }

