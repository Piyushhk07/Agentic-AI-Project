"""Explainability package for baseline ML models."""

from __future__ import annotations

from app.ml.explainability.shap_explainer import compute_shap_explanations

__all__ = ["compute_shap_explanations"]

