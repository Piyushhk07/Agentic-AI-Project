"""Machine learning dataset preparation, feature engineering, and validation."""

from __future__ import annotations

from app.ml.dataset_builder import DatasetBuilder, DatasetBuildResult
from app.ml.dataset_contract import (
    DATASET_VERSION,
    ELIGIBLE_STATUSES,
    EXCLUDED_STATUSES,
    FAILURE_STATUSES,
    FEATURE_COLUMNS,
    FEATURE_SCHEMA_VERSION,
    FEATURE_SPECS,
    METADATA_COLUMNS,
    PROHIBITED_LEAKAGE_COLUMNS,
    TARGET_COLUMN,
)
from app.ml.dataset_splitter import PurgedSplitRecord, TemporalDatasetSplitter, TemporalSplitResult
from app.ml.dataset_validator import DatasetQualityReport, DatasetValidator
from app.ml.feature_pipeline import (
    AgentRecord,
    ExcludedRecord,
    ExecutionRecord,
    PointInTimeFeatureBuilder,
    TelemetryEventRecord,
    ToolCallRecord,
    assert_no_leakage,
)

__all__ = [
    "AgentRecord",
    "DATASET_VERSION",
    "DatasetBuildResult",
    "DatasetBuilder",
    "DatasetQualityReport",
    "DatasetValidator",
    "ELIGIBLE_STATUSES",
    "EXCLUDED_STATUSES",
    "ExcludedRecord",
    "ExecutionRecord",
    "FAILURE_STATUSES",
    "FEATURE_COLUMNS",
    "FEATURE_SCHEMA_VERSION",
    "FEATURE_SPECS",
    "METADATA_COLUMNS",
    "PROHIBITED_LEAKAGE_COLUMNS",
    "PointInTimeFeatureBuilder",
    "PurgedSplitRecord",
    "TARGET_COLUMN",
    "TelemetryEventRecord",
    "TemporalDatasetSplitter",
    "TemporalSplitResult",
    "ToolCallRecord",
    "assert_no_leakage",
]
