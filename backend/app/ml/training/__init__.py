"""Training package for baseline ML models."""

from __future__ import annotations

from app.ml.training.baseline_trainer import (
    BaselineTrainingPipeline,
    LoadedDatasetSplits,
    load_and_verify_splits,
)

__all__ = [
    "BaselineTrainingPipeline",
    "LoadedDatasetSplits",
    "load_and_verify_splits",
]

