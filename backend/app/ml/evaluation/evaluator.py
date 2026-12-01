"""Baseline ML Model Evaluation and Temporal Breakdown Utilities.

Computes classification, probability calibration, anomaly detection, and
temporal-regime / outcome breakdown metrics strictly on held-out splits.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
from sklearn.metrics import (
    accuracy_score,
    average_precision_score,
    brier_score_loss,
    confusion_matrix,
    f1_score,
    precision_score,
    recall_score,
    roc_auc_score,
)


def compute_classifier_metrics(
    y_true: np.ndarray,
    y_proba: np.ndarray,
    threshold: float = 0.5,
) -> dict[str, Any]:
    """Compute binary classification and calibration metrics for a probabilistic classifier."""
    y_pred = (y_proba >= threshold).astype(int)
    cm = confusion_matrix(y_true, y_pred, labels=[0, 1])
    tn, fp, fn, tp = (int(cm[0, 0]), int(cm[0, 1]), int(cm[1, 0]), int(cm[1, 1]))

    has_both_classes = len(np.unique(y_true)) == 2
    roc_auc = float(roc_auc_score(y_true, y_proba)) if has_both_classes else None
    pr_auc = float(average_precision_score(y_true, y_proba)) if int(y_true.sum()) > 0 else None

    return {
        "threshold": round(float(threshold), 4),
        "accuracy": round(float(accuracy_score(y_true, y_pred)), 4),
        "precision": round(float(precision_score(y_true, y_pred, zero_division=0)), 4),
        "recall": round(float(recall_score(y_true, y_pred, zero_division=0)), 4),
        "f1_score": round(float(f1_score(y_true, y_pred, zero_division=0)), 4),
        "roc_auc": round(roc_auc, 4) if roc_auc is not None else None,
        "pr_auc": round(pr_auc, 4) if pr_auc is not None else None,
        "brier_score": round(float(brier_score_loss(y_true, y_proba)), 4),
        "confusion_matrix": {"tn": tn, "fp": fp, "fn": fn, "tp": tp},
        "false_positive_rate": round(fp / (fp + tn), 4) if (fp + tn) > 0 else 0.0,
        "false_negative_rate": round(fn / (fn + tp), 4) if (fn + tp) > 0 else 0.0,
    }


def compute_anomaly_metrics(
    y_true: np.ndarray,
    anomaly_scores: np.ndarray,
    anomaly_preds: np.ndarray,
) -> dict[str, Any]:
    """Compute evaluation metrics for unsupervised Isolation Forest outputs.

    Args:
        y_true: Ground-truth binary failure labels (0=succeeded, 1=failed/timeout).
        anomaly_scores: Continuous anomaly score where higher = more anomalous
            (i.e., ``-model.decision_function(X)``).
        anomaly_preds: Binary anomaly flags (1=anomaly, 0=normal).
    """
    cm = confusion_matrix(y_true, anomaly_preds, labels=[0, 1])
    tn, fp, fn, tp = (int(cm[0, 0]), int(cm[0, 1]), int(cm[1, 0]), int(cm[1, 1]))

    has_both_classes = len(np.unique(y_true)) == 2
    roc_auc = float(roc_auc_score(y_true, anomaly_scores)) if has_both_classes else None
    pr_auc = float(average_precision_score(y_true, anomaly_scores)) if int(y_true.sum()) > 0 else None

    return {
        "accuracy": round(float(accuracy_score(y_true, anomaly_preds)), 4),
        "precision": round(float(precision_score(y_true, anomaly_preds, zero_division=0)), 4),
        "recall": round(float(recall_score(y_true, anomaly_preds, zero_division=0)), 4),
        "f1_score": round(float(f1_score(y_true, anomaly_preds, zero_division=0)), 4),
        "roc_auc": round(roc_auc, 4) if roc_auc is not None else None,
        "pr_auc": round(pr_auc, 4) if pr_auc is not None else None,
        "predicted_anomaly_rate": round(float(anomaly_preds.mean()), 4),
        "confusion_matrix": {"tn": tn, "fp": fp, "fn": fn, "tp": tp},
    }


def select_threshold_on_validation(
    y_val: np.ndarray,
    y_val_proba: np.ndarray,
) -> tuple[float, list[dict[str, float]]]:
    """Select probability threshold on validation data only by maximizing F1-score.

    Tie-breaking favors higher recall. Never touches test data.
    """
    best_threshold = 0.5
    best_f1 = -1.0
    best_recall = -1.0
    sweep: list[dict[str, float]] = []

    for thr in np.linspace(0.15, 0.85, 71):
        thr_val = round(float(thr), 4)
        preds = (y_val_proba >= thr_val).astype(int)
        f1 = float(f1_score(y_val, preds, zero_division=0))
        prec = float(precision_score(y_val, preds, zero_division=0))
        rec = float(recall_score(y_val, preds, zero_division=0))
        if round(thr_val * 100) % 10 == 0:
            sweep.append(
                {
                    "threshold": thr_val,
                    "precision": round(prec, 4),
                    "recall": round(rec, 4),
                    "f1": round(f1, 4),
                }
            )
        if f1 > best_f1 or (abs(f1 - best_f1) < 1e-9 and rec > best_recall):
            best_f1 = f1
            best_recall = rec
            best_threshold = thr_val

    return best_threshold, sweep


def analyze_status_and_regime_breakdown(
    split_df: pd.DataFrame,
    y_proba: np.ndarray,
    threshold: float,
    regime_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Evaluate predictions across failed vs. timeout statuses and temporal regimes."""
    y_pred = (y_proba >= threshold).astype(int)
    work = split_df[["execution_id", "status", "target_will_fail"]].copy()
    work["y_proba"] = y_proba
    work["y_pred"] = y_pred

    # Breakdown by terminal status (succeeded / failed / timeout)
    status_breakdown: dict[str, dict[str, Any]] = {}
    for status_name, grp in work.groupby("status"):
        n = len(grp)
        predicted_pos = int((grp["y_pred"] == 1).sum())
        status_breakdown[str(status_name)] = {
            "count": n,
            "predicted_positive": predicted_pos,
            "detection_or_flag_rate": round(predicted_pos / n, 4) if n > 0 else 0.0,
            "mean_predicted_proba": round(float(grp["y_proba"].mean()), 4) if n > 0 else 0.0,
        }

    # Breakdown by temporal regime (audit metadata outside model features)
    regime_breakdown: dict[str, dict[str, Any]] = {}
    if regime_map:
        work["regime"] = work["execution_id"].map(lambda eid: regime_map.get(str(eid), "unknown"))
        for regime_name, grp in work.groupby("regime"):
            y_t = grp["target_will_fail"].to_numpy()
            y_p = grp["y_proba"].to_numpy()
            metrics = compute_classifier_metrics(y_t, y_p, threshold=threshold)
            metrics["count"] = len(grp)
            metrics["positives"] = int(y_t.sum())
            metrics["positive_ratio"] = round(float(y_t.mean()), 4)
            regime_breakdown[str(regime_name)] = metrics

    return {
        "by_terminal_status": status_breakdown,
        "by_temporal_regime": regime_breakdown,
    }

