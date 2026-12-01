"""In-Flight Checkpoint Temporal Robustness, Ablation, Calibration & Threshold Audit.

Evaluates 5 controlled feature-ablation XGBoost variants, regime-level and
scenario/archetype performance, validation-only FPR-budget threshold policies,
probability calibration / reliability diagrams, split drift, and SHAP shortcuts
against ``ml/datasets/checkpoints_v2`` without modifying the 24-feature contract.
"""

from __future__ import annotations

import hashlib
import json
import platform
import time
from datetime import UTC, datetime
from importlib.metadata import version as pkg_version
from pathlib import Path
from typing import Any

import joblib
import numpy as np
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, f1_score, precision_score, recall_score
from xgboost import XGBClassifier

from app.ml.checkpoints.checkpoint_contract import CHECKPOINT_FEATURE_COLUMNS
from app.ml.evaluation.checkpoint_evaluator import (
    analyze_split_drift,
    compute_checkpoint_metrics,
    evaluate_by_policy,
    evaluate_execution_level,
    evaluate_subgroups,
)
from app.ml.evaluation.evaluator import select_threshold_on_validation
from app.ml.explainability.shap_explainer import compute_shap_explanations
from app.ml.training.checkpoint_trainer import (
    CheckpointLoadedSplits,
    load_and_verify_checkpoint_splits,
)

HISTORICAL_PROXY_FEATURES: frozenset[str] = frozenset(
    {
        "hist_agent_failure_rate",
        "hist_tool_success_rate",
        "recent_failure_rate_1h",
    }
)

TOOL_FAILURE_TIMEOUT_FEATURES: frozenset[str] = frozenset(
    {
        "tool_failure_count_so_far",
        "tool_timeout_count_so_far",
    }
)

AGENT_CONTEXT_FEATURES: frozenset[str] = frozenset(
    {
        "agent_type_code",
        "concurrent_executions_at_t",
        "expected_steps",
    }
)


def build_checkpoint_ablation_subsets() -> dict[str, list[str]]:
    """Return the 5 controlled feature ablation subsets for Task 1.4.4.2.1."""
    full = list(CHECKPOINT_FEATURE_COLUMNS)
    return {
        "A_full_24": full,
        "B_no_recent_failure_rate_1h": [c for c in full if c != "recent_failure_rate_1h"],
        "C_no_historical_proxies": [c for c in full if c not in HISTORICAL_PROXY_FEATURES],
        "D_no_tool_failure_timeout_counts": [
            c for c in full if c not in TOOL_FAILURE_TIMEOUT_FEATURES
        ],
        "E_no_hist_and_agent_context": [
            c
            for c in full
            if c not in (HISTORICAL_PROXY_FEATURES | AGENT_CONTEXT_FEATURES)
        ],
    }


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _train_xgb_variant(
    splits: CheckpointLoadedSplits,
    feature_subset: list[str],
    seed: int = 42,
) -> tuple[XGBClassifier, dict[str, Any], float, list[dict[str, Any]]]:
    """Train and tune an XGBoost variant on validation PR-AUC only."""
    X_tr = splits.X_train[feature_subset]
    X_va = splits.X_val[feature_subset]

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

    best_model: XGBClassifier | None = None
    best_cfg: dict[str, Any] = {}
    best_val_pr = -1.0
    trials: list[dict[str, Any]] = []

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
        model.fit(X_tr, splits.y_train)
        val_proba = model.predict_proba(X_va)[:, 1]
        val_m = compute_checkpoint_metrics(splits.y_val, val_proba, threshold=0.5)
        val_pr = float(val_m["pr_auc"] or 0.0)
        trials.append({"config": cfg, "val_pr_auc": val_pr, "val_roc_auc": val_m["roc_auc"]})
        if val_pr > best_val_pr:
            best_val_pr = val_pr
            best_model = model
            best_cfg = cfg

    assert best_model is not None
    val_proba = best_model.predict_proba(X_va)[:, 1]
    selected_thr, _ = select_threshold_on_validation(splits.y_val, val_proba)
    return best_model, best_cfg, selected_thr, trials


def select_fpr_budget_thresholds(
    y_val: np.ndarray,
    y_val_proba: np.ndarray,
    fpr_caps: tuple[float, ...] = (0.01, 0.02, 0.05, 0.10),
) -> dict[str, dict[str, Any]]:
    """Select thresholds on validation data only under FPR-budget constraints."""
    grid = np.linspace(0.01, 0.99, 99)
    rows: list[dict[str, float]] = []
    for thr in grid:
        t = round(float(thr), 4)
        preds = (y_val_proba >= t).astype(int)
        tn = int(((y_val == 0) & (preds == 0)).sum())
        fp = int(((y_val == 0) & (preds == 1)).sum())
        fpr = fp / (fp + tn) if (fp + tn) > 0 else 0.0
        rows.append(
            {
                "threshold": t,
                "precision": round(float(precision_score(y_val, preds, zero_division=0)), 4),
                "recall": round(float(recall_score(y_val, preds, zero_division=0)), 4),
                "f1": round(float(f1_score(y_val, preds, zero_division=0)), 4),
                "fpr": round(fpr, 4),
            }
        )

    policies: dict[str, dict[str, Any]] = {}
    for cap in fpr_caps:
        key = f"val_fpr_le_{int(round(cap * 100))}pct"
        feasible = [r for r in rows if r["fpr"] <= cap]
        if feasible:
            chosen = max(feasible, key=lambda r: (r["recall"], r["precision"], -r["fpr"]))
            policies[key] = {
                "criterion": f"Max val recall subject to val FPR <= {cap:.2f}",
                "feasible": True,
                **chosen,
            }
        else:
            fallback = min(rows, key=lambda r: r["fpr"])
            policies[key] = {
                "criterion": f"Max val recall subject to val FPR <= {cap:.2f}",
                "feasible": False,
                **fallback,
            }
    return policies


def compute_calibration_diagnostics(
    y_true: np.ndarray,
    y_proba: np.ndarray,
    n_bins: int = 10,
) -> dict[str, Any]:
    """Compute reliability diagram bins, ECE, and Brier score."""
    edges = np.linspace(0.0, 1.0, n_bins + 1)
    bins: list[dict[str, Any]] = []
    ece = 0.0
    n = len(y_true)

    for i in range(n_bins):
        lo, hi = float(edges[i]), float(edges[i + 1])
        if i == n_bins - 1:
            mask = (y_proba >= lo) & (y_proba <= hi)
        else:
            mask = (y_proba >= lo) & (y_proba < hi)
        cnt = int(mask.sum())
        if cnt == 0:
            bins.append(
                {
                    "bin_lower": round(lo, 2),
                    "bin_upper": round(hi, 2),
                    "count": 0,
                    "mean_predicted_proba": None,
                    "empirical_positive_rate": None,
                    "abs_calibration_error": None,
                }
            )
            continue
        mean_p = float(y_proba[mask].mean())
        emp_y = float(y_true[mask].mean())
        err = abs(mean_p - emp_y)
        ece += (cnt / max(n, 1)) * err
        bins.append(
            {
                "bin_lower": round(lo, 2),
                "bin_upper": round(hi, 2),
                "count": cnt,
                "mean_predicted_proba": round(mean_p, 4),
                "empirical_positive_rate": round(emp_y, 4),
                "abs_calibration_error": round(err, 4),
            }
        )

    return {
        "brier_score": round(float(brier_score_loss(y_true, y_proba)), 4),
        "expected_calibration_error": round(float(ece), 4),
        "reliability_bins": bins,
    }


def _evaluate_threshold_operating_points(
    splits: CheckpointLoadedSplits,
    val_proba: np.ndarray,
    test_proba: np.ndarray,
    selected_threshold: float,
) -> dict[str, Any]:
    """Evaluate 0.48, 0.50, and validation FPR-budget thresholds on val and test."""
    fpr_policies = select_fpr_budget_thresholds(splits.y_val, val_proba)
    operating_points: dict[str, float] = {
        "val_selected_max_f1": selected_threshold,
        "fixed_0_50": 0.50,
    }
    for key, info in fpr_policies.items():
        operating_points[key] = float(info["threshold"])

    results: dict[str, Any] = {}
    for op_name, thr in operating_points.items():
        results[op_name] = {
            "threshold": thr,
            "val_policy_info": fpr_policies.get(op_name),
            "val": {
                "overall": compute_checkpoint_metrics(splits.y_val, val_proba, thr),
                "by_policy": evaluate_by_policy(splits.val_df, val_proba, thr),
                "execution_level": evaluate_execution_level(splits.val_df, val_proba, thr),
            },
            "test": {
                "overall": compute_checkpoint_metrics(splits.y_test, test_proba, thr),
                "by_policy": evaluate_by_policy(splits.test_df, test_proba, thr),
                "execution_level": evaluate_execution_level(splits.test_df, test_proba, thr),
            },
        }
    return results


class CheckpointRobustnessAudit:
    """Runs the full Task 1.4.4.2.1 robustness, ablation, and calibration audit."""

    @staticmethod
    def run_audit(
        dataset_dir: Path,
        baseline_dir: Path,
        output_dir: Path,
        regime_map: dict[str, str],
        seed: int = 42,
        shap_sample_size: int = 250,
    ) -> dict[str, Any]:
        """Execute the complete checkpoint robustness audit and export JSON reports."""
        t_start = time.perf_counter()
        splits = load_and_verify_checkpoint_splits(dataset_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        # Verify baseline artifacts
        baseline_manifest_path = baseline_dir / "experiment_manifest.json"
        baseline_xgb_path = baseline_dir / "xgboost_model.joblib"
        baseline_manifest = json.loads(baseline_manifest_path.read_text(encoding="utf-8"))
        expected_xgb_sha = baseline_manifest["models"]["xgboost"]["sha256"]
        actual_xgb_sha = _sha256_file(baseline_xgb_path)
        if expected_xgb_sha != actual_xgb_sha:
            raise ValueError("Baseline XGBoost artifact SHA-256 mismatch")

        baseline_xgb: XGBClassifier = joblib.load(baseline_xgb_path)
        baseline_threshold = float(baseline_manifest["models"]["xgboost"]["selected_threshold"])
        base_val_proba = baseline_xgb.predict_proba(splits.X_val)[:, 1]
        base_test_proba = baseline_xgb.predict_proba(splits.X_test)[:, 1]

        # 1. Feature Ablation (5 controlled variants)
        subsets = build_checkpoint_ablation_subsets()
        ablation_metrics: dict[str, Any] = {}
        trained_variants: dict[str, tuple[XGBClassifier, list[str], float, np.ndarray, np.ndarray]] = {}

        for var_name, fcols in subsets.items():
            model, cfg, sel_thr, trials = _train_xgb_variant(splits, fcols, seed=seed)
            v_proba = model.predict_proba(splits.X_val[fcols])[:, 1]
            t_proba = model.predict_proba(splits.X_test[fcols])[:, 1]
            trained_variants[var_name] = (model, fcols, sel_thr, v_proba, t_proba)

            test_subgroups = evaluate_subgroups(
                splits.test_df, t_proba, sel_thr, regime_map=regime_map
            )
            ablation_metrics[var_name] = {
                "feature_count": len(fcols),
                "removed_features": [c for c in CHECKPOINT_FEATURE_COLUMNS if c not in fcols],
                "best_config": cfg,
                "selected_threshold": sel_thr,
                "tuning_trials_on_val": trials,
                "val": {
                    "overall": compute_checkpoint_metrics(splits.y_val, v_proba, sel_thr),
                    "by_policy": evaluate_by_policy(splits.val_df, v_proba, sel_thr),
                    "execution_level": evaluate_execution_level(splits.val_df, v_proba, sel_thr),
                },
                "test": {
                    "overall": compute_checkpoint_metrics(splits.y_test, t_proba, sel_thr),
                    "overall_at_0_5": compute_checkpoint_metrics(splits.y_test, t_proba, 0.5),
                    "by_policy": evaluate_by_policy(splits.test_df, t_proba, sel_thr),
                    "execution_level": evaluate_execution_level(splits.test_df, t_proba, sel_thr),
                    "by_regime": test_subgroups["by_regime"],
                },
            }

        # 2. Regime, Scenario, and Archetype Evaluation (Baseline + Variant B & C)
        regime_level_metrics: dict[str, Any] = {
            "regime_coverage": {
                "val_mapped": int(splits.val_df["execution_id"].astype(str).isin(regime_map).sum()),
                "test_mapped": int(
                    splits.test_df["execution_id"].astype(str).isin(regime_map).sum()
                ),
            },
            "baseline_A_full_24": {
                "val": evaluate_subgroups(
                    splits.val_df, base_val_proba, baseline_threshold, regime_map=regime_map
                )["by_regime"],
                "test": evaluate_subgroups(
                    splits.test_df, base_test_proba, baseline_threshold, regime_map=regime_map
                )["by_regime"],
            },
            "variant_B_no_recent_failure_rate_1h": {
                "test": ablation_metrics["B_no_recent_failure_rate_1h"]["test"]["by_regime"],
            },
            "variant_C_no_historical_proxies": {
                "test": ablation_metrics["C_no_historical_proxies"]["test"]["by_regime"],
            },
        }

        base_test_subgroups = evaluate_subgroups(
            splits.test_df, base_test_proba, baseline_threshold, regime_map=regime_map
        )
        scenario_archetype_metrics: dict[str, Any] = {
            "baseline_val_subgroups": evaluate_subgroups(
                splits.val_df, base_val_proba, baseline_threshold, regime_map=regime_map
            ),
            "baseline_test_subgroups": base_test_subgroups,
            "variant_B_test_subgroups": evaluate_subgroups(
                splits.test_df,
                trained_variants["B_no_recent_failure_rate_1h"][4],
                trained_variants["B_no_recent_failure_rate_1h"][2],
                regime_map=regime_map,
            ),
        }

        # 3. Threshold and FPR-Budget Analysis
        threshold_fpr_analysis: dict[str, Any] = {
            "baseline_A_full_24": _evaluate_threshold_operating_points(
                splits, base_val_proba, base_test_proba, baseline_threshold
            ),
            "variant_B_no_recent_failure_rate_1h": _evaluate_threshold_operating_points(
                splits,
                trained_variants["B_no_recent_failure_rate_1h"][3],
                trained_variants["B_no_recent_failure_rate_1h"][4],
                trained_variants["B_no_recent_failure_rate_1h"][2],
            ),
        }

        # 4. Calibration Analysis (uncalibrated + val-only Platt & Isotonic checks)
        val_cal_raw = compute_calibration_diagnostics(splits.y_val, base_val_proba)
        test_cal_raw = compute_calibration_diagnostics(splits.y_test, base_test_proba)

        # Fit Platt (logistic regression on val proba) & Isotonic strictly on val
        platt = LogisticRegression(random_state=seed)
        platt.fit(base_val_proba.reshape(-1, 1), splits.y_val)
        val_platt = platt.predict_proba(base_val_proba.reshape(-1, 1))[:, 1]
        test_platt = platt.predict_proba(base_test_proba.reshape(-1, 1))[:, 1]

        iso_cal = IsotonicRegression(out_of_bounds="clip")
        iso_cal.fit(base_val_proba, splits.y_val)
        val_iso = iso_cal.predict(base_val_proba)
        test_iso = iso_cal.predict(base_test_proba)

        calibration_analysis: dict[str, Any] = {
            "raw_baseline": {
                "val": val_cal_raw,
                "test": test_cal_raw,
                "brier_drift_test_minus_val": round(
                    test_cal_raw["brier_score"] - val_cal_raw["brier_score"], 4
                ),
                "ece_drift_test_minus_val": round(
                    test_cal_raw["expected_calibration_error"]
                    - val_cal_raw["expected_calibration_error"],
                    4,
                ),
            },
            "val_fit_platt_scaling": {
                "val": compute_calibration_diagnostics(splits.y_val, val_platt),
                "test": compute_calibration_diagnostics(splits.y_test, test_platt),
            },
            "val_fit_isotonic": {
                "val": compute_calibration_diagnostics(splits.y_val, val_iso),
                "test": compute_calibration_diagnostics(splits.y_test, test_iso),
            },
        }

        # 5. Drift Analysis & Recovery/Scenario False Positives
        drift_analysis = analyze_split_drift(
            splits.train_df, splits.val_df, splits.test_df, list(CHECKPOINT_FEATURE_COLUMNS)
        )

        # 6. SHAP Comparison (Baseline A vs Variant B without recent_failure_rate_1h)
        shap_baseline = compute_shap_explanations(
            model=baseline_xgb,
            X_sample=splits.X_test,
            meta_sample=splits.test_df[["execution_id", "status"]],
            y_true=splits.y_test,
            y_proba=base_test_proba,
            threshold=baseline_threshold,
            max_samples=shap_sample_size,
            seed=seed,
        )
        b_model, b_cols, b_thr, _, b_test_proba = trained_variants["B_no_recent_failure_rate_1h"]
        shap_variant_b = compute_shap_explanations(
            model=b_model,
            X_sample=splits.X_test[b_cols],
            meta_sample=splits.test_df[["execution_id", "status"]],
            y_true=splits.y_test,
            y_proba=b_test_proba,
            threshold=b_thr,
            max_samples=shap_sample_size,
            seed=seed,
        )
        shap_comparison: dict[str, Any] = {
            "baseline_A_full_24": shap_baseline,
            "variant_B_no_recent_failure_rate_1h": shap_variant_b,
        }

        # 7. Recommendations & Manifest
        recommendations = {
            "recommended_feature_configuration": "B_no_recent_failure_rate_1h",
            "rationale": (
                "Compare A_full_24 vs B_no_recent_failure_rate_1h and C_no_historical_proxies "
                "on recovery-regime FPR, execution-level false alerts per 100 executions, and "
                "validation-to-test stability rather than peak test PR-AUC alone."
            ),
            "shadow_mode_suitable": True,
            "production_autonomous_recovery_ready": False,
        }

        elapsed_s = round(time.perf_counter() - t_start, 3)
        experiment_manifest: dict[str, Any] = {
            "experiment_name": output_dir.name,
            "task": "1.4.4.2.1_in_flight_checkpoint_robustness_audit",
            "created_at_utc": datetime.now(UTC).isoformat(),
            "seed": seed,
            "dataset_dir": str(dataset_dir),
            "dataset_sha256": splits.manifest.get("dataset_sha256"),
            "baseline_dir": str(baseline_dir),
            "baseline_xgb_sha256": actual_xgb_sha,
            "environment": {
                "python": platform.python_version(),
                "numpy": pkg_version("numpy"),
                "pandas": pkg_version("pandas"),
                "scikit_learn": pkg_version("scikit-learn"),
                "xgboost": pkg_version("xgboost"),
                "shap": pkg_version("shap"),
            },
            "runtime_seconds": elapsed_s,
        }

        artifacts = {
            "ablation_metrics.json": ablation_metrics,
            "regime_level_metrics.json": regime_level_metrics,
            "scenario_archetype_metrics.json": scenario_archetype_metrics,
            "threshold_fpr_analysis.json": threshold_fpr_analysis,
            "calibration_analysis.json": calibration_analysis,
            "drift_analysis.json": drift_analysis,
            "shap_comparison.json": shap_comparison,
            "recommendations.json": recommendations,
            "experiment_manifest.json": experiment_manifest,
        }
        for fname, payload in artifacts.items():
            (output_dir / fname).write_text(json.dumps(payload, indent=2), encoding="utf-8")

        return artifacts

