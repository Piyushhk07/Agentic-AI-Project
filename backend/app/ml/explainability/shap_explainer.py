"""SHAP Explainability Module for Tree-Based Failure Predictors.

Computes global feature importance and representative local prediction
explanations on a bounded sample using CPU TreeExplainer. Keeps SHAP outputs
strictly separate from model predictions and never treats importance as causality.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
import shap


def compute_shap_explanations(
    model: Any,
    X_sample: pd.DataFrame,
    meta_sample: pd.DataFrame,
    y_true: np.ndarray,
    y_proba: np.ndarray,
    threshold: float,
    max_samples: int = 200,
    seed: int = 42,
) -> dict[str, Any]:
    """Compute global SHAP importances and representative local explanations.

    Args:
        model: Trained tree-based classifier (e.g., XGBClassifier).
        X_sample: Feature matrix (strictly the 25 model input columns).
        meta_sample: Metadata DataFrame aligned with X_sample (execution_id, status).
        y_true: Ground-truth binary target labels.
        y_proba: Predicted failure probabilities.
        threshold: Selected decision threshold.
        max_samples: Maximum rows for SHAP calculation (CPU/RAM budget guard).
        seed: Deterministic seed for subsampling if len(X_sample) > max_samples.

    Returns:
        Dictionary containing global_importance and local_examples.
    """
    n = len(X_sample)
    if n == 0:
        return {"sample_size": 0, "global_importance": [], "local_examples": {}}

    if n > max_samples:
        rng = np.random.default_rng(seed)
        idx = np.sort(rng.choice(n, size=max_samples, replace=False))
        X_sub = X_sample.iloc[idx].reset_index(drop=True)
        meta_sub = meta_sample.iloc[idx].reset_index(drop=True)
        y_sub = y_true[idx]
        p_sub = y_proba[idx]
    else:
        X_sub = X_sample.reset_index(drop=True)
        meta_sub = meta_sample.reset_index(drop=True)
        y_sub = y_true
        p_sub = y_proba

    explainer = shap.TreeExplainer(model)
    shap_values = np.asarray(explainer.shap_values(X_sub))
    if shap_values.ndim == 3:
        # Handle binary classifiers returning (n_samples, n_features, 2)
        shap_values = shap_values[:, :, 1]

    expected_val = explainer.expected_value
    if isinstance(expected_val, list | np.ndarray):
        base_value = float(np.asarray(expected_val).ravel()[-1])
    else:
        base_value = float(expected_val)

    feature_names = list(X_sub.columns)
    mean_abs = np.mean(np.abs(shap_values), axis=0)
    mean_signed = np.mean(shap_values, axis=0)

    global_importance = [
        {
            "feature": feature_names[i],
            "mean_abs_shap": round(float(mean_abs[i]), 6),
            "mean_signed_shap": round(float(mean_signed[i]), 6),
        }
        for i in np.argsort(-mean_abs)
    ]

    # Select representative local examples: TP, FP, FN, TN
    preds = (p_sub >= threshold).astype(int)
    local_examples: dict[str, dict[str, Any]] = {}

    selectors = {
        "highest_risk_true_positive": np.where((y_sub == 1) & (preds == 1))[0],
        "false_positive_example": np.where((y_sub == 0) & (preds == 1))[0],
        "false_negative_example": np.where((y_sub == 1) & (preds == 0))[0],
        "lowest_risk_true_negative": np.where((y_sub == 0) & (preds == 0))[0],
    }

    for label, indices in selectors.items():
        if len(indices) == 0:
            continue
        if "lowest" in label:
            chosen = int(indices[np.argmin(p_sub[indices])])
        else:
            chosen = int(indices[np.argmax(p_sub[indices])])

        row_shap = shap_values[chosen]
        top_idx = np.argsort(-np.abs(row_shap))[:5]
        local_examples[label] = {
            "execution_id": str(meta_sub.iloc[chosen]["execution_id"]),
            "actual_status": str(meta_sub.iloc[chosen]["status"]),
            "actual_label": int(y_sub[chosen]),
            "predicted_proba": round(float(p_sub[chosen]), 4),
            "base_value_logit": round(base_value, 4),
            "top_contributions": [
                {
                    "feature": feature_names[j],
                    "feature_value": float(X_sub.iloc[chosen, j]),
                    "shap_value": round(float(row_shap[j]), 6),
                    "direction": "increases_risk" if row_shap[j] > 0 else "decreases_risk",
                }
                for j in top_idx
            ],
        }

    return {
        "sample_size": len(X_sub),
        "base_value_logit": round(base_value, 4),
        "global_importance": global_importance,
        "local_examples": local_examples,
    }

