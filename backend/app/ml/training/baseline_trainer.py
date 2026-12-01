"""Baseline ML Training Pipeline (DummyClassifier, XGBoost, IsolationForest).

Enforces strict temporal and metadata leakage guards before fitting:
- Only the 25 FEATURE_COLUMNS are passed to models (verified via assert_no_leakage).
- Train/val/test execution_id disjointness and purged temporal boundaries are
  verified prior to training.
- Hyperparameter and threshold selection use validation data ONLY.
- Test split is evaluated once at the end and never used for tuning.
- CPU-only execution calibrated for 8 GB RAM / Intel Core i5.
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

from app.ml.dataset_contract import FEATURE_COLUMNS, TARGET_COLUMN
from app.ml.evaluation.evaluator import (
    analyze_status_and_regime_breakdown,
    compute_anomaly_metrics,
    compute_classifier_metrics,
    select_threshold_on_validation,
)
from app.ml.explainability.shap_explainer import compute_shap_explanations
from app.ml.feature_pipeline import assert_no_leakage


@dataclass(frozen=True)
class LoadedDatasetSplits:
    """Validated train/val/test DataFrames and feature/target matrices."""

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


def load_and_verify_splits(dataset_dir: Path) -> LoadedDatasetSplits:
    """Load split CSVs from *dataset_dir* and enforce leakage/temporal invariants."""
    manifest_path = dataset_dir / "manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"Missing manifest.json in {dataset_dir}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    train_df = pd.read_csv(dataset_dir / "train.csv")
    val_df = pd.read_csv(dataset_dir / "val.csv")
    test_df = pd.read_csv(dataset_dir / "test.csv")

    if len(train_df) == 0 or len(val_df) == 0 or len(test_df) == 0:
        raise ValueError("All splits (train, val, test) must be non-empty")

    # 1. Execution ID disjointness
    train_ids = set(train_df["execution_id"])
    val_ids = set(val_df["execution_id"])
    test_ids = set(test_df["execution_id"])
    if (train_ids & val_ids) or (train_ids & test_ids) or (val_ids & test_ids):
        raise ValueError("Leakage error: execution_id overlap detected across splits")

    # 2. Purged temporal boundary verification
    val_min_pred = pd.to_datetime(val_df["prediction_time"], utc=True).min()
    test_min_pred = pd.to_datetime(test_df["prediction_time"], utc=True).min()
    train_max_comp = pd.to_datetime(train_df["completed_at"], utc=True).max()
    val_max_comp = pd.to_datetime(val_df["completed_at"], utc=True).max()

    if train_max_comp >= val_min_pred:
        raise ValueError("Temporal leakage: train.completed_at overlaps val.prediction_time")
    if val_max_comp >= test_min_pred:
        raise ValueError("Temporal leakage: val.completed_at overlaps test.prediction_time")

    # 3. Feature contract & leakage guard
    feature_cols = list(FEATURE_COLUMNS)
    assert_no_leakage(feature_cols)
    for split_name, sdf in (("train", train_df), ("val", val_df), ("test", test_df)):
        missing = [c for c in feature_cols if c not in sdf.columns]
        if missing:
            raise ValueError(f"Split '{split_name}' missing feature columns: {missing}")

    X_train = train_df[feature_cols].copy()
    y_train = train_df[TARGET_COLUMN].to_numpy(dtype=np.int64)
    X_val = val_df[feature_cols].copy()
    y_val = val_df[TARGET_COLUMN].to_numpy(dtype=np.int64)
    X_test = test_df[feature_cols].copy()
    y_test = test_df[TARGET_COLUMN].to_numpy(dtype=np.int64)

    return LoadedDatasetSplits(
        train_df=train_df,
        val_df=val_df,
        test_df=test_df,
        X_train=X_train,
        y_train=y_train,
        X_val=X_val,
        y_val=y_val,
        X_test=X_test,
        y_test=y_test,
        manifest=manifest,
    )


class BaselineTrainingPipeline:
    """Reproducible CPU-first training and evaluation pipeline."""

    @staticmethod
    def run_experiment(
        dataset_dir: Path,
        output_dir: Path,
        seed: int = 42,
        shap_sample_size: int = 200,
        regime_map: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Train DummyClassifier, XGBoost, and IsolationForest and export results.

        Args:
            dataset_dir: Path to versioned dataset (e.g. ``ml/datasets/v3``).
            output_dir: Path to save artifacts and reports (e.g. ``ml/experiments/baseline_v1``).
            seed: Deterministic random seed.
            shap_sample_size: Maximum rows used for SHAP TreeExplainer.
            regime_map: Optional execution_id -> regime mapping for evaluation-only breakdown.

        Returns:
            Dictionary containing evaluation_report, experiment_manifest, and shap_summary.
        """
        t_start = time.perf_counter()
        splits = load_and_verify_splits(dataset_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        # ------------------------------------------------------------------
        # 1. DummyClassifier Baseline (stratified on train only)
        # ------------------------------------------------------------------
        dummy_model = DummyClassifier(strategy="stratified", random_state=seed)
        dummy_model.fit(splits.X_train, splits.y_train)
        dummy_val_proba = dummy_model.predict_proba(splits.X_val)[:, 1]
        dummy_test_proba = dummy_model.predict_proba(splits.X_test)[:, 1]
        dummy_val_metrics = compute_classifier_metrics(splits.y_val, dummy_val_proba, threshold=0.5)
        dummy_test_metrics = compute_classifier_metrics(splits.y_test, dummy_test_proba, threshold=0.5)

        # ------------------------------------------------------------------
        # 2. XGBoost Classifier (CPU-only, tuned on train -> val PR-AUC ONLY)
        # ------------------------------------------------------------------
        n_pos = int((splits.y_train == 1).sum())
        n_neg = int((splits.y_train == 0).sum())
        scale_pos_weight = round(n_neg / max(n_pos, 1), 4)

        candidate_configs = [
            {"max_depth": 3, "learning_rate": 0.05, "n_estimators": 150, "min_child_weight": 3},
            {"max_depth": 4, "learning_rate": 0.05, "n_estimators": 150, "min_child_weight": 3},
            {"max_depth": 5, "learning_rate": 0.05, "n_estimators": 150, "min_child_weight": 5},
            {"max_depth": 4, "learning_rate": 0.10, "n_estimators": 120, "min_child_weight": 3},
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
            val_metrics = compute_classifier_metrics(splits.y_val, val_proba, threshold=0.5)
            val_pr = float(val_metrics["pr_auc"] or 0.0)
            tuning_trials.append(
                {
                    "config": cfg,
                    "val_pr_auc": val_pr,
                    "val_roc_auc": val_metrics["roc_auc"],
                    "val_brier": val_metrics["brier_score"],
                }
            )
            if val_pr > best_val_pr_auc:
                best_val_pr_auc = val_pr
                best_xgb = model
                best_cfg = cfg

        assert best_xgb is not None
        xgb_val_proba = best_xgb.predict_proba(splits.X_val)[:, 1]
        selected_threshold, threshold_sweep = select_threshold_on_validation(
            splits.y_val, xgb_val_proba
        )

        xgb_val_metrics_default = compute_classifier_metrics(
            splits.y_val, xgb_val_proba, threshold=0.5
        )
        xgb_val_metrics_selected = compute_classifier_metrics(
            splits.y_val, xgb_val_proba, threshold=selected_threshold
        )

        # Single final evaluation on test split
        xgb_test_proba = best_xgb.predict_proba(splits.X_test)[:, 1]
        xgb_test_metrics_default = compute_classifier_metrics(
            splits.y_test, xgb_test_proba, threshold=0.5
        )
        xgb_test_metrics_selected = compute_classifier_metrics(
            splits.y_test, xgb_test_proba, threshold=selected_threshold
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
        iso_val_metrics = compute_anomaly_metrics(splits.y_val, iso_val_scores, iso_val_preds)

        iso_test_scores = -iso_model.decision_function(splits.X_test)
        iso_test_preds = (iso_model.predict(splits.X_test) == -1).astype(int)
        iso_test_metrics = compute_anomaly_metrics(splits.y_test, iso_test_scores, iso_test_preds)

        # ------------------------------------------------------------------
        # 4. Temporal & Terminal Status Breakdown (validation & test)
        # ------------------------------------------------------------------
        val_breakdown = analyze_status_and_regime_breakdown(
            splits.val_df, xgb_val_proba, threshold=selected_threshold, regime_map=regime_map
        )
        test_breakdown = analyze_status_and_regime_breakdown(
            splits.test_df, xgb_test_proba, threshold=selected_threshold, regime_map=regime_map
        )

        # ------------------------------------------------------------------
        # 5. SHAP Explainability (TreeExplainer on bounded test sample)
        # ------------------------------------------------------------------
        shap_summary = compute_shap_explanations(
            model=best_xgb,
            X_sample=splits.X_test,
            meta_sample=splits.test_df[["execution_id", "status"]],
            y_true=splits.y_test,
            y_proba=xgb_test_proba,
            threshold=selected_threshold,
            max_samples=shap_sample_size,
            seed=seed,
        )

        # ------------------------------------------------------------------
        # 6. Persist Artifacts & Experiment Manifest
        # ------------------------------------------------------------------
        dummy_path = output_dir / "dummy_classifier.joblib"
        xgb_path = output_dir / "xgboost_model.joblib"
        iso_path = output_dir / "isolation_forest.joblib"

        joblib.dump(dummy_model, dummy_path)
        joblib.dump(best_xgb, xgb_path)
        joblib.dump(iso_model, iso_path)

        elapsed_s = round(time.perf_counter() - t_start, 3)

        evaluation_report: dict[str, Any] = {
            "split_distributions": {
                "train": {
                    "count": int(len(splits.y_train)),
                    "positives": n_pos,
                    "negatives": n_neg,
                    "positive_ratio": round(n_pos / len(splits.y_train), 4),
                },
                "val": {
                    "count": int(len(splits.y_val)),
                    "positives": int(splits.y_val.sum()),
                    "negatives": int((splits.y_val == 0).sum()),
                    "positive_ratio": round(float(splits.y_val.mean()), 4),
                },
                "test": {
                    "count": int(len(splits.y_test)),
                    "positives": int(splits.y_test.sum()),
                    "negatives": int((splits.y_test == 0).sum()),
                    "positive_ratio": round(float(splits.y_test.mean()), 4),
                },
            },
            "dummy_classifier": {
                "strategy": "stratified",
                "val": dummy_val_metrics,
                "test": dummy_test_metrics,
            },
            "xgboost": {
                "best_config": best_cfg,
                "scale_pos_weight": scale_pos_weight,
                "selected_threshold": selected_threshold,
                "threshold_selection_method": "Max F1 on validation split (tie-break higher recall)",
                "tuning_trials_on_val": tuning_trials,
                "threshold_sweep_on_val": threshold_sweep,
                "val_at_0_5": xgb_val_metrics_default,
                "val_at_selected_threshold": xgb_val_metrics_selected,
                "test_at_0_5": xgb_test_metrics_default,
                "test_at_selected_threshold": xgb_test_metrics_selected,
            },
            "isolation_forest": {
                "training_population": "All training executions (X_train, label-free)",
                "contamination": "auto",
                "val": iso_val_metrics,
                "test": iso_test_metrics,
            },
            "temporal_and_status_breakdown": {
                "val": val_breakdown,
                "test": test_breakdown,
            },
            "runtime_seconds": elapsed_s,
        }

        experiment_manifest: dict[str, Any] = {
            "experiment_name": output_dir.name,
            "created_at_utc": datetime.now(UTC).isoformat(),
            "seed": seed,
            "dataset_version": splits.manifest.get("dataset_version"),
            "dataset_sha256": splits.manifest.get("dataset_sha256"),
            "dataset_run_id": splits.manifest.get("provenance", {}).get("dataset_run_id"),
            "feature_columns": list(FEATURE_COLUMNS),
            "feature_count": len(FEATURE_COLUMNS),
            "split_sizes": {
                "train": len(splits.y_train),
                "val": len(splits.y_val),
                "test": len(splits.y_test),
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
        (output_dir / "experiment_manifest.json").write_text(
            json.dumps(experiment_manifest, indent=2), encoding="utf-8"
        )
        (output_dir / "shap_summary.json").write_text(
            json.dumps(shap_summary, indent=2), encoding="utf-8"
        )

        return {
            "evaluation_report": evaluation_report,
            "experiment_manifest": experiment_manifest,
            "shap_summary": shap_summary,
        }

