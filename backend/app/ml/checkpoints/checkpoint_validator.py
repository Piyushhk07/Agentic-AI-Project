"""Checkpoint Dataset Quality Validator."""

from __future__ import annotations

from collections import Counter
from typing import Any

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from app.ml.checkpoints.checkpoint_contract import (
    CHECKPOINT_FEATURE_COLUMNS,
    CHECKPOINT_FEATURE_SPECS,
    CHECKPOINT_PROHIBITED_LEAKAGE_COLUMNS,
    MIN_HORIZON_MS,
    TARGET_COLUMN,
)
from app.ml.checkpoints.checkpoint_feature_builder import CheckpointExcludedRecord
from app.ml.checkpoints.checkpoint_splitter import CheckpointSplitResult


class CheckpointQualityReport(BaseModel):
    """Structured quality and integrity report for an in-flight checkpoint dataset."""

    model_config = ConfigDict(frozen=True)

    is_valid: bool
    total_checkpoints: int
    unique_executions: int
    positive_checkpoints: int
    negative_checkpoints: int
    positive_class_ratio: float
    feature_count: int
    missing_value_counts: dict[str, int] = Field(default_factory=dict)
    infinite_value_counts: dict[str, int] = Field(default_factory=dict)
    constant_features: list[str] = Field(default_factory=list)
    duplicate_checkpoint_ids: int = 0
    duplicate_exec_policy_pairs: int = 0
    cross_split_execution_overlap: int = 0
    invalid_target_count: int = 0
    invalid_timestamp_count: int = 0
    point_in_time_violations: int = 0
    leakage_columns_detected: list[str] = Field(default_factory=list)
    policy_distribution: dict[str, int] = Field(default_factory=dict)
    archetype_distribution: dict[str, int] = Field(default_factory=dict)
    scenario_distribution_audit: dict[str, int] = Field(default_factory=dict)
    excluded_reasons: dict[str, int] = Field(default_factory=dict)
    early_failure_coverage_pct: float = 0.0
    ingestion_time_available: bool = False
    ingestion_time_limitation: str = ""
    errors: list[str] = Field(default_factory=list)


class CheckpointDatasetValidator:
    """Validates an engineered checkpoint DataFrame and split result."""

    @staticmethod
    def validate(
        df: pd.DataFrame,
        split_result: CheckpointSplitResult | None = None,
        excluded: list[CheckpointExcludedRecord] | None = None,
        stats: dict[str, Any] | None = None,
        feature_columns: tuple[str, ...] = CHECKPOINT_FEATURE_COLUMNS,
    ) -> CheckpointQualityReport:
        errors: list[str] = []
        excluded_list = excluded or []
        excluded_reasons = dict(Counter(r.reason for r in excluded_list))
        stats_dict = stats or {}

        leakage_cols = sorted(set(feature_columns) & CHECKPOINT_PROHIBITED_LEAKAGE_COLUMNS)
        if leakage_cols:
            errors.append(f"Leakage columns in feature_columns: {leakage_cols}")

        missing_cols = [c for c in feature_columns if c not in df.columns]
        if missing_cols:
            errors.append(f"Missing feature columns: {missing_cols}")

        dup_cp_ids = int(df["checkpoint_id"].duplicated().sum()) if "checkpoint_id" in df.columns else 0
        if dup_cp_ids > 0:
            errors.append(f"Duplicate checkpoint_ids: {dup_cp_ids}")

        dup_pairs = (
            int(df.duplicated(subset=["execution_id", "checkpoint_policy"]).sum())
            if {"execution_id", "checkpoint_policy"}.issubset(df.columns)
            else 0
        )
        if dup_pairs > 0:
            errors.append(f"Duplicate (execution_id, checkpoint_policy) pairs: {dup_pairs}")

        cross_overlap = 0
        if split_result is not None:
            tr = set(split_result.train["execution_id"])
            va = set(split_result.val["execution_id"])
            te = set(split_result.test["execution_id"])
            cross_overlap = len((tr & va) | (tr & te) | (va & te))
            if cross_overlap > 0:
                errors.append(f"Cross-split execution_id overlap: {cross_overlap}")

        invalid_targets = 0
        pos_count = neg_count = 0
        if TARGET_COLUMN in df.columns and len(df) > 0:
            invalid_targets = int((~df[TARGET_COLUMN].isin([0, 1])).sum())
            if invalid_targets > 0:
                errors.append(f"Invalid target labels: {invalid_targets}")
            pos_count = int((df[TARGET_COLUMN] == 1).sum())
            neg_count = int((df[TARGET_COLUMN] == 0).sum())

        missing_counts: dict[str, int] = {}
        infinite_counts: dict[str, int] = {}
        constant_features: list[str] = []
        spec_map = {s.name: s for s in CHECKPOINT_FEATURE_SPECS}

        for col in feature_columns:
            if col not in df.columns:
                continue
            s = df[col]
            na = int(s.isna().sum())
            if na > 0:
                missing_counts[col] = na
                errors.append(f"Feature '{col}' has {na} missing values")
            arr = pd.to_numeric(s, errors="coerce").to_numpy(dtype=np.float64, copy=False)
            infs = int(np.isinf(arr).sum())
            if infs > 0:
                infinite_counts[col] = infs
                errors.append(f"Feature '{col}' has {infs} infinite values")
            if len(df) > 1 and int(s.nunique(dropna=True)) <= 1:
                constant_features.append(col)
            spec = spec_map.get(col)
            if spec is not None and len(df) > 0:
                if spec.min_value is not None and float(np.nanmin(arr)) < spec.min_value:
                    errors.append(f"Feature '{col}' below min_value={spec.min_value}")
                if spec.max_value is not None and float(np.nanmax(arr)) > spec.max_value:
                    errors.append(f"Feature '{col}' above max_value={spec.max_value}")

        invalid_ts = 0
        pit_violations = 0
        if len(df) > 0:
            cp_ts = pd.to_datetime(df["checkpoint_time"], utc=True, errors="coerce")
            st_ts = pd.to_datetime(df["execution_started_at"], utc=True, errors="coerce")
            co_ts = pd.to_datetime(df["completed_at"], utc=True, errors="coerce")
            invalid_ts = int(cp_ts.isna().sum() + st_ts.isna().sum() + co_ts.isna().sum())
            if invalid_ts > 0:
                errors.append(f"Invalid checkpoint/execution timestamps: {invalid_ts}")
            else:
                pit_violations += int((cp_ts < st_ts).sum())
                pit_violations += int(
                    ((co_ts - cp_ts).dt.total_seconds() * 1000.0 <= MIN_HORIZON_MS).sum()
                )
                if pit_violations > 0:
                    errors.append(f"Point-in-time / horizon violations: {pit_violations}")

        total_cp = len(df)
        unique_execs = int(df["execution_id"].nunique()) if "execution_id" in df.columns else 0
        pos_ratio = round(pos_count / total_cp, 4) if total_cp > 0 else 0.0

        policy_dist = (
            {str(k): int(v) for k, v in df["checkpoint_policy"].value_counts().items()}
            if "checkpoint_policy" in df.columns
            else {}
        )
        arch_dist = (
            {str(k): int(v) for k, v in df["archetype"].value_counts().items()}
            if "archetype" in df.columns
            else {}
        )
        scen_dist = (
            {str(k): int(v) for k, v in df["scenario"].value_counts().items()}
            if "scenario" in df.columns
            else {}
        )

        return CheckpointQualityReport(
            is_valid=len(errors) == 0,
            total_checkpoints=total_cp,
            unique_executions=unique_execs,
            positive_checkpoints=pos_count,
            negative_checkpoints=neg_count,
            positive_class_ratio=pos_ratio,
            feature_count=len([c for c in feature_columns if c in df.columns]),
            missing_value_counts=missing_counts,
            infinite_value_counts=infinite_counts,
            constant_features=constant_features,
            duplicate_checkpoint_ids=dup_cp_ids,
            duplicate_exec_policy_pairs=dup_pairs,
            cross_split_execution_overlap=cross_overlap,
            invalid_target_count=invalid_targets,
            invalid_timestamp_count=invalid_ts,
            point_in_time_violations=pit_violations,
            leakage_columns_detected=leakage_cols,
            policy_distribution=policy_dist,
            archetype_distribution=arch_dist,
            scenario_distribution_audit=scen_dist,
            excluded_reasons=excluded_reasons,
            early_failure_coverage_pct=float(stats_dict.get("early_failure_coverage_pct", 0.0)),
            ingestion_time_available=bool(stats_dict.get("ingestion_time_available", False)),
            ingestion_time_limitation=str(stats_dict.get("ingestion_time_limitation", "")),
            errors=errors,
        )

