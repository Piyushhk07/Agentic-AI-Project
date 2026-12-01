"""Dataset Quality Validation and Leakage Auditing.

Validates engineered ML datasets against the dataset contract and produces a
structured DatasetQualityReport covering completeness, types, duplicates,
class imbalance, constant features, infinite values, timestamps, and leakage.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from app.ml.dataset_contract import (
    FEATURE_COLUMNS,
    FEATURE_SPECS,
    PROHIBITED_LEAKAGE_COLUMNS,
    TARGET_COLUMN,
)
from app.ml.feature_pipeline import ExcludedRecord


class DatasetQualityReport(BaseModel):
    """Structured dataset validation and quality summary."""

    model_config = ConfigDict(frozen=True)

    is_valid: bool
    eligible_executions: int
    successful_executions: int
    failed_executions: int
    class_distribution: dict[str, int]
    positive_class_ratio: float
    class_imbalance_warning: str | None = None
    feature_count: int
    missing_value_counts: dict[str, int] = Field(default_factory=dict)
    infinite_value_counts: dict[str, int] = Field(default_factory=dict)
    constant_features: list[str] = Field(default_factory=list)
    invalid_type_columns: list[str] = Field(default_factory=list)
    duplicate_execution_ids: int = 0
    invalid_target_count: int = 0
    invalid_timestamp_count: int = 0
    leakage_columns_detected: list[str] = Field(default_factory=list)
    excluded_execution_count: int = 0
    excluded_reasons: dict[str, int] = Field(default_factory=dict)
    errors: list[str] = Field(default_factory=list)


class DatasetValidator:
    """Validates an engineered feature DataFrame against the ML dataset contract."""

    @staticmethod
    def validate(
        df: pd.DataFrame,
        excluded: list[ExcludedRecord] | None = None,
        feature_columns: tuple[str, ...] = FEATURE_COLUMNS,
    ) -> DatasetQualityReport:
        """Run all dataset quality and leakage checks on *df*.

        Args:
            df: Engineered dataset DataFrame.
            excluded: Optional list of ExcludedRecord from the feature builder.
            feature_columns: Feature column names expected in the model input matrix.

        Returns:
            DatasetQualityReport detailing all checks and any blocking errors.
        """
        excluded_list = excluded or []
        excluded_reasons = dict(Counter(r.reason for r in excluded_list))
        errors: list[str] = []

        # 1. Leakage check on feature columns
        leakage_cols = sorted(set(feature_columns) & PROHIBITED_LEAKAGE_COLUMNS)
        if leakage_cols:
            errors.append(f"Leakage columns present in feature_columns: {leakage_cols}")

        # 2. Missing required columns
        missing_cols = [c for c in feature_columns if c not in df.columns]
        if missing_cols:
            errors.append(f"Missing expected feature columns: {missing_cols}")
        if TARGET_COLUMN not in df.columns:
            errors.append(f"Missing target column: {TARGET_COLUMN}")

        # 3. Duplicate execution_id check
        duplicate_count = 0
        if "execution_id" in df.columns and len(df) > 0:
            duplicate_count = int(df["execution_id"].duplicated().sum())
            if duplicate_count > 0:
                errors.append(f"Detected {duplicate_count} duplicate execution_id rows")

        # 4. Target label validity
        invalid_target_count = 0
        successful_executions = 0
        failed_executions = 0
        if TARGET_COLUMN in df.columns and len(df) > 0:
            valid_mask = df[TARGET_COLUMN].isin([0, 1])
            invalid_target_count = int((~valid_mask).sum())
            if invalid_target_count > 0:
                errors.append(f"Detected {invalid_target_count} invalid target labels (expected 0 or 1)")
            successful_executions = int((df[TARGET_COLUMN] == 0).sum())
            failed_executions = int((df[TARGET_COLUMN] == 1).sum())

        eligible_executions = len(df)
        positive_ratio = (
            round(failed_executions / eligible_executions, 4) if eligible_executions > 0 else 0.0
        )

        imbalance_warning: str | None = None
        if eligible_executions > 0:
            if failed_executions == 0 or successful_executions == 0:
                imbalance_warning = "Single-class dataset: only one target class present"
            elif positive_ratio < 0.05 or positive_ratio > 0.95:
                imbalance_warning = (
                    f"Severe class imbalance detected (positive_class_ratio={positive_ratio})"
                )

        # 5. Missing values, infinite values, types, constant features, bounds
        missing_counts: dict[str, int] = {}
        infinite_counts: dict[str, int] = {}
        constant_features: list[str] = []
        invalid_type_columns: list[str] = []

        spec_map = {s.name: s for s in FEATURE_SPECS}
        for col in feature_columns:
            if col not in df.columns:
                continue
            series = df[col]
            na_count = int(series.isna().sum())
            if na_count > 0:
                missing_counts[col] = na_count
                errors.append(f"Feature '{col}' contains {na_count} missing values")

            if not pd.api.types.is_numeric_dtype(series):
                invalid_type_columns.append(col)
                errors.append(f"Feature '{col}' has non-numeric dtype: {series.dtype}")
                continue

            arr = series.to_numpy(dtype=np.float64, copy=False)
            inf_count = int(np.isinf(arr).sum())
            if inf_count > 0:
                infinite_counts[col] = inf_count
                errors.append(f"Feature '{col}' contains {inf_count} infinite values")

            if len(df) > 1 and int(series.nunique(dropna=True)) <= 1:
                constant_features.append(col)

            spec = spec_map.get(col)
            if spec is not None and len(df) > 0:
                if spec.min_value is not None and float(np.nanmin(arr)) < spec.min_value:
                    errors.append(
                        f"Feature '{col}' has values below min_value={spec.min_value}"
                    )
                if spec.max_value is not None and float(np.nanmax(arr)) > spec.max_value:
                    errors.append(
                        f"Feature '{col}' has values above max_value={spec.max_value}"
                    )

        # 6. Timestamp validity
        invalid_timestamp_count = 0
        if "prediction_time" in df.columns and len(df) > 0:
            parsed_pred = pd.to_datetime(df["prediction_time"], utc=True, errors="coerce")
            invalid_pred = int(parsed_pred.isna().sum())
            invalid_timestamp_count += invalid_pred
            if "completed_at" in df.columns:
                parsed_comp = pd.to_datetime(df["completed_at"], utc=True, errors="coerce")
                invalid_comp = int(parsed_comp.isna().sum())
                invalid_timestamp_count += invalid_comp
                both_valid = (~parsed_pred.isna()) & (~parsed_comp.isna())
                inverted = int((parsed_comp[both_valid] < parsed_pred[both_valid]).sum())
                invalid_timestamp_count += inverted
            if invalid_timestamp_count > 0:
                errors.append(f"Detected {invalid_timestamp_count} invalid timestamp entries")

        is_valid = len(errors) == 0
        return DatasetQualityReport(
            is_valid=is_valid,
            eligible_executions=eligible_executions,
            successful_executions=successful_executions,
            failed_executions=failed_executions,
            class_distribution={"0": successful_executions, "1": failed_executions},
            positive_class_ratio=positive_ratio,
            class_imbalance_warning=imbalance_warning,
            feature_count=len([c for c in feature_columns if c in df.columns]),
            missing_value_counts=missing_counts,
            infinite_value_counts=infinite_counts,
            constant_features=constant_features,
            invalid_type_columns=invalid_type_columns,
            duplicate_execution_ids=duplicate_count,
            invalid_target_count=invalid_target_count,
            invalid_timestamp_count=invalid_timestamp_count,
            leakage_columns_detected=leakage_cols,
            excluded_execution_count=len(excluded_list),
            excluded_reasons=excluded_reasons,
            errors=errors,
        )

    @staticmethod
    def report_to_dict(report: DatasetQualityReport) -> dict[str, Any]:
        """Serialize a DatasetQualityReport to a JSON-compatible dictionary."""
        return report.model_dump()

