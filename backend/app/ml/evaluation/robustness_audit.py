"""Temporal Robustness, Feature Ablation, Threshold & Isolation Forest Audit.

Evaluates temporal proxy dependence, controlled feature ablations, recovery-regime
error patterns, validation-only threshold policies, and Isolation Forest sensitivity
against a frozen dataset without modifying the canonical 25-feature contract.
"""

from __future__ import annotations

import hashlib
import json
import platform
from datetime import UTC, datetime
from importlib.metadata import version as pkg_version
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest
from sklearn.metrics import f1_score, precision_score, recall_score
from xgboost import XGBClassifier

from app.ml.dataset_contract import FEATURE_COLUMNS
from app.ml.evaluation.evaluator import (
    compute_anomaly_metrics,
    compute_classifier_metrics,
    select_threshold_on_validation,
)
from app.ml.feature_pipeline import assert_no_leakage
from app.ml.training.baseline_trainer import load_and_verify_splits

PROXY_FEATURES: tuple[str, ...] = (
    "agent_age_hours",
    "hist_exec_count",
    "hist_failure_rate",
    "hist_error_event_rate",
    "hist_success_rate",
    "recent_failure_rate_1h",
)

TEMPORAL_PROXY_GROUP: frozenset[str] = frozenset(
    {
        "agent_age_hours",
        "hist_exec_count",
        "hist_success_rate",
        "hist_failure_rate",
        "hist_timeout_rate",
        "hist_error_event_rate",
        "recent_failure_rate_1h",
    }
)


def build_ablation_feature_subsets() -> dict[str, list[str]]:
    """Return the 4 controlled experimental feature subsets (without altering contract)."""
    full = list(FEATURE_COLUMNS)
    return {
        "full_25": full,
        "no_agent_age": [c for c in full if c != "agent_age_hours"],
        "no_age_no_hist_count": [
            c for c in full if c not in ("agent_age_hours", "hist_exec_count")
        ],
        "no_temporal_history_proxies": [c for c in full if c not in TEMPORAL_PROXY_GROUP],
    }


def select_threshold_policies_on_validation(
    y_val: np.ndarray,
    y_val_proba: np.ndarray,
) -> dict[str, dict[str, Any]]:
    """Select alternative decision thresholds strictly on validation data."""
    grid = np.linspace(0.05, 0.95, 91)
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
                "precision": float(precision_score(y_val, preds, zero_division=0)),
                "recall": float(recall_score(y_val, preds, zero_division=0)),
                "f1": float(f1_score(y_val, preds, zero_division=0)),
                "fpr": fpr,
            }
        )

    policies: dict[str, dict[str, Any]] = {}

    # 1. Max F1
    max_f1_row = max(rows, key=lambda r: (r["f1"], r["recall"]))
    policies["max_f1"] = {"criterion": "Maximize validation F1", **max_f1_row}

    # 2-4. Max recall subject to FPR <= 10%, 20%, 30%
    for fpr_cap in (0.10, 0.20, 0.30):
        feasible = [r for r in rows if r["fpr"] <= fpr_cap]
        key = f"max_recall_fpr_{int(fpr_cap * 100)}"
        if feasible:
            chosen = max(feasible, key=lambda r: (r["recall"], r["precision"]))
            policies[key] = {
                "criterion": f"Maximize validation recall with val FPR <= {fpr_cap:.2f}",
                "feasible": True,
                **chosen,
            }
        else:
            fallback = min(rows, key=lambda r: r["fpr"])
            policies[key] = {
                "criterion": f"Maximize validation recall with val FPR <= {fpr_cap:.2f}",
                "feasible": False,
                **fallback,
            }

    # 5. Max precision subject to recall >= 0.50
    feasible_rec = [r for r in rows if r["recall"] >= 0.50]
    if feasible_rec:
        chosen_p = max(feasible_rec, key=lambda r: (r["precision"], r["f1"]))
        policies["max_precision_min_recall_50"] = {
            "criterion": "Maximize validation precision with val recall >= 0.50",
            "feasible": True,
            **chosen_p,
        }
    else:
        fallback_p = max(rows, key=lambda r: r["recall"])
        policies["max_precision_min_recall_50"] = {
            "criterion": "Maximize validation precision with val recall >= 0.50",
            "feasible": False,
            **fallback_p,
        }

    return policies


def _split_ids_sha256(df: pd.DataFrame) -> str:
    joined = "\n".join(df["execution_id"].astype(str).tolist()).encode("utf-8")
    return hashlib.sha256(joined).hexdigest()


class RobustnessAuditRunner:
    """Runs temporal proxy, ablation, recovery, threshold, and IsolationForest audits."""

    @staticmethod
    def run_audit(
        dataset_dir: Path,
        baseline_dir: Path,
        output_dir: Path,
        seed: int = 42,
        regime_map: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Execute all robustness audits and write outputs to *output_dir*."""
        splits = load_and_verify_splits(dataset_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        # Load frozen baseline models
        xgb_baseline = joblib.load(baseline_dir / "xgboost_model.joblib")
        iso_baseline = joblib.load(baseline_dir / "isolation_forest.joblib")
        baseline_report = json.loads((baseline_dir / "evaluation_report.json").read_text(encoding="utf-8"))
        baseline_thr = float(baseline_report["xgboost"]["selected_threshold"])

        # ------------------------------------------------------------------
        # 1. Temporal Proxy Dependence Audit
        # ------------------------------------------------------------------
        full_df = pd.concat([splits.train_df, splits.val_df, splits.test_df], ignore_index=True)
        pred_epoch = pd.to_datetime(full_df["prediction_time"], utc=True).astype("int64") / 1e9
        proxy_analysis: dict[str, Any] = {}

        for feat in PROXY_FEATURES:
            s_all = full_df[feat].astype(float)
            proxy_analysis[feat] = {
                "corr_with_prediction_time": round(float(s_all.corr(pred_epoch)), 4)
                if s_all.std() > 0
                else 0.0,
                "corr_with_agent_type_code": round(
                    float(s_all.corr(full_df["agent_type_code"].astype(float))), 4
                )
                if s_all.std() > 0
                else 0.0,
                "corr_with_target": round(
                    float(s_all.corr(full_df["target_will_fail"].astype(float))), 4
                )
                if s_all.std() > 0
                else 0.0,
                "split_stats": {
                    sname: {
                        "mean": round(float(sdf[feat].mean()), 4),
                        "std": round(float(sdf[feat].std()), 4),
                        "median": round(float(sdf[feat].median()), 4),
                        "max": round(float(sdf[feat].max()), 4),
                    }
                    for sname, sdf in (
                        ("train", splits.train_df),
                        ("val", splits.val_df),
                        ("test", splits.test_df),
                    )
                },
            }

        # ------------------------------------------------------------------
        # 2. Controlled Feature Ablations (train -> val tuning -> test once)
        # ------------------------------------------------------------------
        subsets = build_ablation_feature_subsets()
        n_pos = int((splits.y_train == 1).sum())
        n_neg = int((splits.y_train == 0).sum())
        scale_pos_weight = round(n_neg / max(n_pos, 1), 4)

        candidate_configs = [
            {"max_depth": 3, "learning_rate": 0.05, "n_estimators": 150, "min_child_weight": 3},
            {"max_depth": 4, "learning_rate": 0.05, "n_estimators": 150, "min_child_weight": 3},
            {"max_depth": 5, "learning_rate": 0.05, "n_estimators": 150, "min_child_weight": 5},
            {"max_depth": 4, "learning_rate": 0.10, "n_estimators": 120, "min_child_weight": 3},
        ]

        ablation_results: dict[str, Any] = {}
        for exp_name, cols in subsets.items():
            assert_no_leakage(cols)
            X_tr = splits.train_df[cols]
            X_va = splits.val_df[cols]
            X_te = splits.test_df[cols]

            best_model: XGBClassifier | None = None
            best_cfg: dict[str, Any] = {}
            best_val_pr = -1.0

            for cfg in candidate_configs:
                m = XGBClassifier(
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
                m.fit(X_tr, splits.y_train)
                vp = m.predict_proba(X_va)[:, 1]
                vm = compute_classifier_metrics(splits.y_val, vp, threshold=0.5)
                if float(vm["pr_auc"] or 0.0) > best_val_pr:
                    best_val_pr = float(vm["pr_auc"] or 0.0)
                    best_model = m
                    best_cfg = cfg

            assert best_model is not None
            val_proba = best_model.predict_proba(X_va)[:, 1]
            sel_thr, _ = select_threshold_on_validation(splits.y_val, val_proba)
            test_proba = best_model.predict_proba(X_te)[:, 1]

            ablation_results[exp_name] = {
                "feature_count": len(cols),
                "excluded_features": [c for c in FEATURE_COLUMNS if c not in cols],
                "best_config": best_cfg,
                "selected_threshold": sel_thr,
                "val_at_selected": compute_classifier_metrics(splits.y_val, val_proba, sel_thr),
                "test_at_0_5": compute_classifier_metrics(splits.y_test, test_proba, 0.5),
                "test_at_selected": compute_classifier_metrics(splits.y_test, test_proba, sel_thr),
            }

        # ------------------------------------------------------------------
        # 3. Alert Threshold Policy Comparison (baseline_v1 XGBoost)
        # ------------------------------------------------------------------
        base_val_proba = xgb_baseline.predict_proba(splits.X_val)[:, 1]
        base_test_proba = xgb_baseline.predict_proba(splits.X_test)[:, 1]
        val_policies = select_threshold_policies_on_validation(splits.y_val, base_val_proba)

        threshold_comparison: dict[str, Any] = {}
        for pname, pinfo in val_policies.items():
            thr = float(pinfo["threshold"])
            threshold_comparison[pname] = {
                "criterion": pinfo["criterion"],
                "feasible_on_val": pinfo.get("feasible", True),
                "selected_threshold": thr,
                "val_metrics": compute_classifier_metrics(splits.y_val, base_val_proba, thr),
                "test_metrics": compute_classifier_metrics(splits.y_test, base_test_proba, thr),
            }

        # ------------------------------------------------------------------
        # 4. Recovery-Regime Error Analysis (test split)
        # ------------------------------------------------------------------
        recovery_analysis: dict[str, Any] = {}
        if regime_map:
            te_work = splits.test_df.copy()
            te_work["regime"] = te_work["execution_id"].map(
                lambda eid: regime_map.get(str(eid), "unknown")
            )
            te_work["y_proba"] = base_test_proba
            te_work["y_pred"] = (base_test_proba >= baseline_thr).astype(int)

            for rname in ("normal", "incident", "recovery"):
                sub = te_work[te_work["regime"] == rname]
                if len(sub) == 0:
                    continue
                fp_sub = sub[(sub["target_will_fail"] == 0) & (sub["y_pred"] == 1)]
                tn_sub = sub[(sub["target_will_fail"] == 0) & (sub["y_pred"] == 0)]
                fn_sub = sub[(sub["target_will_fail"] == 1) & (sub["y_pred"] == 0)]
                tp_sub = sub[(sub["target_will_fail"] == 1) & (sub["y_pred"] == 1)]

                def _mean_dict(frame: pd.DataFrame) -> dict[str, float] | None:
                    if len(frame) == 0:
                        return None
                    return {
                        "count": int(len(frame)),
                        "hist_error_event_rate": round(float(frame["hist_error_event_rate"].mean()), 4),
                        "recent_failure_rate_1h": round(float(frame["recent_failure_rate_1h"].mean()), 4),
                        "hist_failure_rate": round(float(frame["hist_failure_rate"].mean()), 4),
                        "hist_tool_timeout_rate": round(float(frame["hist_tool_timeout_rate"].mean()), 4),
                        "agent_age_hours": round(float(frame["agent_age_hours"].mean()), 2),
                        "mean_proba": round(float(frame["y_proba"].mean()), 4),
                    }

                recovery_analysis[rname] = {
                    "total": int(len(sub)),
                    "tp": _mean_dict(tp_sub),
                    "fp_false_alarms": _mean_dict(fp_sub),
                    "fn_missed_failures": _mean_dict(fn_sub),
                    "tn": _mean_dict(tn_sub),
                }

        # ------------------------------------------------------------------
        # 5. Isolation Forest Sensitivity & Shift Audit
        # ------------------------------------------------------------------
        iso_train_scores = -iso_baseline.decision_function(splits.X_train)
        iso_val_scores = -iso_baseline.decision_function(splits.X_val)
        iso_test_scores = -iso_baseline.decision_function(splits.X_test)
        iso_test_preds = (iso_baseline.predict(splits.X_test) == -1).astype(int)

        iso_regime_rates: dict[str, Any] = {}
        if regime_map:
            reg_series = splits.test_df["execution_id"].map(
                lambda eid: regime_map.get(str(eid), "unknown")
            )
            for rname in sorted(reg_series.unique()):
                mask = (reg_series == rname).to_numpy()
                iso_regime_rates[str(rname)] = {
                    "count": int(mask.sum()),
                    "anomaly_flag_rate": round(float(iso_test_preds[mask].mean()), 4),
                    "mean_anomaly_score": round(float(iso_test_scores[mask].mean()), 4),
                }

        contamination_sweep: dict[str, Any] = {}
        for contam in ("auto", 0.05, 0.10, 0.15, 0.20):
            iso_c = IsolationForest(
                n_estimators=150,
                contamination=contam,
                random_state=seed,
                n_jobs=2,
            )
            iso_c.fit(splits.X_train)
            v_sc = -iso_c.decision_function(splits.X_val)
            v_pr = (iso_c.predict(splits.X_val) == -1).astype(int)
            t_sc = -iso_c.decision_function(splits.X_test)
            t_pr = (iso_c.predict(splits.X_test) == -1).astype(int)
            contamination_sweep[str(contam)] = {
                "val": compute_anomaly_metrics(splits.y_val, v_sc, v_pr),
                "test": compute_anomaly_metrics(splits.y_test, t_sc, t_pr),
            }

        # Isolation Forest without cumulative time features (agent_age_hours, hist_exec_count)
        no_time_cols = subsets["no_age_no_hist_count"]
        iso_no_time = IsolationForest(
            n_estimators=150, contamination="auto", random_state=seed, n_jobs=2
        )
        iso_no_time.fit(splits.train_df[no_time_cols])
        iso_nt_val_sc = -iso_no_time.decision_function(splits.val_df[no_time_cols])
        iso_nt_val_pr = (iso_no_time.predict(splits.val_df[no_time_cols]) == -1).astype(int)
        iso_nt_test_sc = -iso_no_time.decision_function(splits.test_df[no_time_cols])
        iso_nt_test_pr = (iso_no_time.predict(splits.test_df[no_time_cols]) == -1).astype(int)

        iso_audit = {
            "score_distributions": {
                "train": {
                    "mean": round(float(iso_train_scores.mean()), 4),
                    "std": round(float(iso_train_scores.std()), 4),
                    "p95": round(float(np.percentile(iso_train_scores, 95)), 4),
                },
                "val": {
                    "mean": round(float(iso_val_scores.mean()), 4),
                    "std": round(float(iso_val_scores.std()), 4),
                    "p95": round(float(np.percentile(iso_val_scores, 95)), 4),
                },
                "test": {
                    "mean": round(float(iso_test_scores.mean()), 4),
                    "std": round(float(iso_test_scores.std()), 4),
                    "p95": round(float(np.percentile(iso_test_scores, 95)), 4),
                },
            },
            "test_by_regime": iso_regime_rates,
            "contamination_sweep": contamination_sweep,
            "without_age_and_hist_exec_count": {
                "val": compute_anomaly_metrics(splits.y_val, iso_nt_val_sc, iso_nt_val_pr),
                "test": compute_anomaly_metrics(splits.y_test, iso_nt_test_sc, iso_nt_test_pr),
            },
        }

        report = {
            "temporal_proxy_analysis": proxy_analysis,
            "feature_ablation_comparison": ablation_results,
            "threshold_policy_comparison": threshold_comparison,
            "recovery_regime_analysis": recovery_analysis,
            "isolation_forest_audit": iso_audit,
        }

        manifest = {
            "experiment_name": output_dir.name,
            "created_at_utc": datetime.now(UTC).isoformat(),
            "seed": seed,
            "dataset_version": splits.manifest.get("dataset_version"),
            "dataset_sha256": splits.manifest.get("dataset_sha256"),
            "split_membership_hashes": {
                "train": _split_ids_sha256(splits.train_df),
                "val": _split_ids_sha256(splits.val_df),
                "test": _split_ids_sha256(splits.test_df),
            },
            "ablation_subsets": subsets,
            "environment": {
                "python": platform.python_version(),
                "scikit_learn": pkg_version("scikit-learn"),
                "xgboost": pkg_version("xgboost"),
                "pandas": pkg_version("pandas"),
                "numpy": pkg_version("numpy"),
            },
        }

        (output_dir / "robustness_report.json").write_text(
            json.dumps(report, indent=2), encoding="utf-8"
        )
        (output_dir / "robustness_manifest.json").write_text(
            json.dumps(manifest, indent=2), encoding="utf-8"
        )

        return {"report": report, "manifest": manifest}

