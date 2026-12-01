"""In-Flight Checkpoint Evaluation, Execution Aggregation, and Drift Utilities.

Evaluates checkpoint-level models overall, per checkpoint policy (early_step_2,
mid_50pct), and at the execution level (max predicted probability across an
execution's checkpoints), plus subgroup and temporal-drift diagnostics.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from app.ml.checkpoints.checkpoint_contract import CHECKPOINT_POLICIES, TARGET_COLUMN
from app.ml.evaluation.evaluator import (
    compute_anomaly_metrics,
    compute_classifier_metrics,
)


def compute_checkpoint_metrics(
    y_true: np.ndarray,
    y_proba: np.ndarray,
    threshold: float = 0.5,
) -> dict[str, Any]:
    """Compute binary classification metrics plus false alerts per 100 rows."""
    metrics = compute_classifier_metrics(y_true, y_proba, threshold=threshold)
    n = len(y_true)
    fp = metrics["confusion_matrix"]["fp"]
    metrics["count"] = int(n)
    metrics["positives"] = int(y_true.sum())
    metrics["positive_ratio"] = round(float(y_true.mean()), 4) if n > 0 else 0.0
    metrics["false_alerts_per_100_rows"] = round((fp / n) * 100.0, 2) if n > 0 else 0.0
    return metrics


def evaluate_by_policy(
    split_df: pd.DataFrame,
    y_proba: np.ndarray,
    threshold: float,
) -> dict[str, dict[str, Any]]:
    """Evaluate predictions independently for each checkpoint policy."""
    results: dict[str, dict[str, Any]] = {}
    for policy in CHECKPOINT_POLICIES:
        mask = (split_df["checkpoint_policy"] == policy).to_numpy()
        if not mask.any():
            continue
        y_sub = split_df.loc[mask, TARGET_COLUMN].to_numpy(dtype=np.int64)
        p_sub = y_proba[mask]
        results[policy] = {
            "at_selected_threshold": compute_checkpoint_metrics(y_sub, p_sub, threshold=threshold),
            "at_0_5": compute_checkpoint_metrics(y_sub, p_sub, threshold=0.5),
        }
    return results


def aggregate_execution_level(
    split_df: pd.DataFrame,
    y_proba: np.ndarray,
) -> pd.DataFrame:
    """Aggregate checkpoint predictions to execution level using max probability.

    Verifies that all checkpoints belonging to the same execution share the same
    ground-truth ``target_will_fail`` label before aggregating.
    """
    work = split_df[
        ["execution_id", "checkpoint_policy", "checkpoint_time", "completed_at", "lead_time_ms", TARGET_COLUMN]
    ].copy()
    work["y_proba"] = y_proba

    label_nunique = work.groupby("execution_id")[TARGET_COLUMN].nunique()
    if (label_nunique > 1).any():
        raise ValueError("Inconsistent target_will_fail labels within an execution_id")

    agg = (
        work.groupby("execution_id", sort=False)
        .agg(
            target_will_fail=(TARGET_COLUMN, "max"),
            max_proba=("y_proba", "max"),
            checkpoint_count=("y_proba", "count"),
        )
        .reset_index()
    )
    return agg


def evaluate_execution_level(
    split_df: pd.DataFrame,
    y_proba: np.ndarray,
    threshold: float,
) -> dict[str, Any]:
    """Compute execution-level metrics using max(p) across each execution's checkpoints."""
    agg = aggregate_execution_level(split_df, y_proba)
    y_exec = agg["target_will_fail"].to_numpy(dtype=np.int64)
    p_exec = agg["max_proba"].to_numpy(dtype=np.float64)

    def _with_exec_rates(thr: float) -> dict[str, Any]:
        m = compute_classifier_metrics(y_exec, p_exec, threshold=thr)
        n_exec = len(y_exec)
        fp = m["confusion_matrix"]["fp"]
        m["execution_count"] = int(n_exec)
        m["positive_executions"] = int(y_exec.sum())
        m["positive_ratio"] = round(float(y_exec.mean()), 4) if n_exec > 0 else 0.0
        m["false_alerts_per_100_executions"] = (
            round((fp / n_exec) * 100.0, 2) if n_exec > 0 else 0.0
        )

        # Lead time for true positive executions (earliest checkpoint triggering >= thr)
        work = split_df[["execution_id", "lead_time_ms", TARGET_COLUMN]].copy()
        work["y_proba"] = y_proba
        tp_execs = set(agg.loc[(y_exec == 1) & (p_exec >= thr), "execution_id"])
        if tp_execs:
            triggered = work[
                (work["execution_id"].isin(tp_execs)) & (work["y_proba"] >= thr)
            ]
            first_alert_lead_ms = triggered.groupby("execution_id")["lead_time_ms"].max().to_numpy()
            m["tp_lead_time_seconds"] = {
                "count": int(len(first_alert_lead_ms)),
                "p25": round(float(np.percentile(first_alert_lead_ms, 25)) / 1000.0, 2),
                "median": round(float(np.median(first_alert_lead_ms)) / 1000.0, 2),
                "p75": round(float(np.percentile(first_alert_lead_ms, 75)) / 1000.0, 2),
            }
        else:
            m["tp_lead_time_seconds"] = {"count": 0, "p25": None, "median": None, "p75": None}
        return m

    return {
        "aggregation_rule": "max(predicted_probability) across execution checkpoints; ground-truth verified identical per execution",
        "at_selected_threshold": _with_exec_rates(threshold),
        "at_0_5": _with_exec_rates(0.5),
    }


def evaluate_anomaly_execution_level(
    split_df: pd.DataFrame,
    anomaly_scores: np.ndarray,
    anomaly_preds: np.ndarray,
) -> dict[str, Any]:
    """Aggregate Isolation Forest scores/flags to execution level using max."""
    work = split_df[["execution_id", TARGET_COLUMN]].copy()
    work["score"] = anomaly_scores
    work["pred"] = anomaly_preds
    agg = work.groupby("execution_id", sort=False).agg(
        target_will_fail=(TARGET_COLUMN, "max"),
        max_score=("score", "max"),
        any_pred=("pred", "max"),
    )
    y_exec = agg["target_will_fail"].to_numpy(dtype=np.int64)
    s_exec = agg["max_score"].to_numpy(dtype=np.float64)
    p_exec = agg["any_pred"].to_numpy(dtype=np.int64)
    metrics = compute_anomaly_metrics(y_exec, s_exec, p_exec)
    n_exec = len(y_exec)
    fp = metrics["confusion_matrix"]["fp"]
    metrics["execution_count"] = int(n_exec)
    metrics["positive_executions"] = int(y_exec.sum())
    metrics["false_alerts_per_100_executions"] = (
        round((fp / n_exec) * 100.0, 2) if n_exec > 0 else 0.0
    )
    return metrics


def evaluate_subgroups(
    split_df: pd.DataFrame,
    y_proba: np.ndarray,
    threshold: float,
    regime_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Evaluate predictions across scenario, archetype, terminal status, and regime."""
    work = split_df[["execution_id", "status", "archetype", "scenario", TARGET_COLUMN]].copy()
    work["y_proba"] = y_proba
    work["y_pred"] = (y_proba >= threshold).astype(int)

    def _group_stats(col: str) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for key, grp in work.groupby(col):
            y_t = grp[TARGET_COLUMN].to_numpy(dtype=np.int64)
            y_p = grp["y_proba"].to_numpy(dtype=np.float64)
            n = len(grp)
            pos = int(y_t.sum())
            entry = compute_checkpoint_metrics(y_t, y_p, threshold=threshold)
            entry["small_sample_warning"] = bool(n < 30 or (0 < pos < 10))
            out[str(key)] = entry
        return out

    result: dict[str, Any] = {
        "by_archetype": _group_stats("archetype"),
        "by_scenario": _group_stats("scenario"),
        "by_terminal_status": _group_stats("status"),
    }

    if regime_map:
        work["regime"] = work["execution_id"].astype(str).map(
            lambda eid: regime_map.get(eid, "unknown")
        )
        result["by_regime"] = _group_stats("regime")
    else:
        result["by_regime"] = {}

    return result


def analyze_split_drift(
    train_df: pd.DataFrame,
    val_df: pd.DataFrame,
    test_df: pd.DataFrame,
    feature_cols: list[str],
) -> dict[str, Any]:
    """Compare target prevalence and feature distributions across train, val, and test."""
    target_drift = {
        name: {
            "rows": int(len(df)),
            "executions": int(df["execution_id"].nunique()),
            "positives": int(df[TARGET_COLUMN].sum()),
            "positive_ratio": round(float(df[TARGET_COLUMN].mean()), 4),
        }
        for name, df in (("train", train_df), ("val", val_df), ("test", test_df))
    }

    feature_drift: list[dict[str, Any]] = []
    for col in feature_cols:
        tr_vals = train_df[col].to_numpy(dtype=np.float64)
        va_vals = val_df[col].to_numpy(dtype=np.float64)
        te_vals = test_df[col].to_numpy(dtype=np.float64)

        tr_mean, tr_std = float(np.mean(tr_vals)), float(np.std(tr_vals))
        va_mean = float(np.mean(va_vals))
        te_mean = float(np.mean(te_vals))

        denom = tr_std if tr_std > 1e-9 else 1.0
        smd_val_vs_train = (va_mean - tr_mean) / denom
        smd_test_vs_train = (te_mean - tr_mean) / denom

        feature_drift.append(
            {
                "feature": col,
                "train_mean": round(tr_mean, 4),
                "train_std": round(tr_std, 4),
                "val_mean": round(va_mean, 4),
                "test_mean": round(te_mean, 4),
                "smd_val_vs_train": round(smd_val_vs_train, 4),
                "smd_test_vs_train": round(smd_test_vs_train, 4),
                "abs_smd_test_vs_train": round(abs(smd_test_vs_train), 4),
            }
        )

    feature_drift.sort(key=lambda r: -r["abs_smd_test_vs_train"])

    return {
        "target_prevalence_by_split": target_drift,
        "feature_drift_summary": feature_drift,
        "top_drifted_features_test_vs_train": [
            r["feature"] for r in feature_drift[:8]
        ],
    }

