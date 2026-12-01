"""Temporal Dataset Splitter with Label-Availability Purging.

Splits engineered execution datasets chronologically by `prediction_time`
(train -> validation -> test) and purges any training or validation record
whose outcome (`completed_at`) was not strictly resolved before the next
evaluation period begins:
- Train records must satisfy: `completed_at < min(val.prediction_time)`.
- Validation records must satisfy: `completed_at < min(test.prediction_time)`.
- Future records are never moved into earlier splits.
- Purged records and explicit reasons are recorded for auditability.
- Deterministic sorting by `(prediction_time, execution_id)` and strict
  `execution_id` disjointness are preserved.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from app.ml.dataset_contract import TARGET_COLUMN


@dataclass(frozen=True)
class PurgedSplitRecord:
    """Audit record for a row purged at a temporal split boundary."""

    execution_id: str
    original_split: str
    prediction_time: str
    completed_at: str | None
    reason: str


@dataclass(frozen=True)
class TemporalSplitResult:
    """Container holding purged chronological train/val/test DataFrames and metadata."""

    train: pd.DataFrame
    val: pd.DataFrame
    test: pd.DataFrame
    split_summary: dict[str, dict[str, Any]]
    purged_records: list[PurgedSplitRecord] = field(default_factory=list)
    purged_summary: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


class TemporalDatasetSplitter:
    """Chronological purged splitter for point-in-time execution datasets."""

    @staticmethod
    def split(
        df: pd.DataFrame,
        train_ratio: float = 0.70,
        val_ratio: float = 0.15,
        test_ratio: float = 0.15,
    ) -> TemporalSplitResult:
        """Split *df* chronologically by `prediction_time` and purge unresolved labels.

        Args:
            df: Engineered dataset containing `prediction_time`, `completed_at`,
                and `execution_id`.
            train_ratio: Fraction of earliest executions assigned to train.
            val_ratio: Fraction of middle executions assigned to validation.
            test_ratio: Fraction of latest executions assigned to test.

        Returns:
            TemporalSplitResult with purged train/val/test DataFrames, split
            summaries, purged records, and any sufficiency warnings.

        Raises:
            ValueError: If ratios do not sum to 1.0 or required columns are missing.
        """
        if abs((train_ratio + val_ratio + test_ratio) - 1.0) > 1e-6:
            raise ValueError("train_ratio + val_ratio + test_ratio must equal 1.0")
        for req_col in ("prediction_time", "completed_at", "execution_id"):
            if req_col not in df.columns:
                raise ValueError(f"DataFrame must contain '{req_col}'")

        if len(df) == 0:
            empty = df.copy()
            return TemporalSplitResult(
                train=empty.copy(),
                val=empty.copy(),
                test=empty.copy(),
                split_summary={
                    "train": {"count": 0, "positives": 0, "positive_ratio": 0.0, "purged_count": 0, "start": None, "end": None},
                    "val": {"count": 0, "positives": 0, "positive_ratio": 0.0, "purged_count": 0, "start": None, "end": None},
                    "test": {"count": 0, "positives": 0, "positive_ratio": 0.0, "purged_count": 0, "start": None, "end": None},
                },
                purged_records=[],
                purged_summary={},
                warnings=["Empty dataset: 0 rows in all splits"],
            )

        sorted_df = df.copy()
        sorted_df["_pred_ts"] = pd.to_datetime(sorted_df["prediction_time"], utc=True)
        sorted_df["_comp_ts"] = pd.to_datetime(sorted_df["completed_at"], utc=True, errors="coerce")
        sorted_df = sorted_df.sort_values(
            by=["_pred_ts", "execution_id"], ascending=[True, True]
        ).reset_index(drop=True)

        n = len(sorted_df)
        train_end = int(n * train_ratio)
        val_end = train_end + int(n * val_ratio)

        if n >= 3 and train_end == 0:
            train_end = 1
        if n >= 3 and val_end <= train_end:
            val_end = min(n - 1, train_end + 1)

        train_cand = sorted_df.iloc[:train_end].copy()
        val_cand = sorted_df.iloc[train_end:val_end].copy()
        test_cand = sorted_df.iloc[val_end:].copy()

        # Determine strict prediction boundaries for next evaluation periods
        val_boundary = (
            val_cand["_pred_ts"].min()
            if len(val_cand) > 0
            else (test_cand["_pred_ts"].min() if len(test_cand) > 0 else None)
        )
        test_boundary = test_cand["_pred_ts"].min() if len(test_cand) > 0 else None

        purged_records: list[PurgedSplitRecord] = []

        # Purge train rows whose label was not resolved strictly before val_boundary
        train_df = TemporalDatasetSplitter._purge_split(
            candidates=train_cand,
            split_name="train",
            boundary=val_boundary,
            overlap_reason="train_completed_at_or_after_val_start",
            purged_records=purged_records,
        )

        # Purge val rows whose label was not resolved strictly before test_boundary
        val_df = TemporalDatasetSplitter._purge_split(
            candidates=val_cand,
            split_name="val",
            boundary=test_boundary,
            overlap_reason="val_completed_at_or_after_test_start",
            purged_records=purged_records,
        )

        test_df = test_cand.drop(columns=["_pred_ts", "_comp_ts"]).reset_index(drop=True)

        # Assert strict execution_id disjointness across splits
        train_ids = set(train_df["execution_id"])
        val_ids = set(val_df["execution_id"])
        test_ids = set(test_df["execution_id"])
        if (train_ids & val_ids) or (train_ids & test_ids) or (val_ids & test_ids):
            raise ValueError("Execution ID overlap detected across temporal splits")

        summary = {
            "train": TemporalDatasetSplitter._summarize_split(
                train_df, purged_count=sum(1 for r in purged_records if r.original_split == "train")
            ),
            "val": TemporalDatasetSplitter._summarize_split(
                val_df, purged_count=sum(1 for r in purged_records if r.original_split == "val")
            ),
            "test": TemporalDatasetSplitter._summarize_split(test_df, purged_count=0),
        }

        warnings: list[str] = []
        for split_name, split_df in (("train", train_df), ("val", val_df), ("test", test_df)):
            if len(split_df) == 0:
                warnings.append(f"Split '{split_name}' is empty after temporal purging")
            elif TARGET_COLUMN in split_df.columns and split_df[TARGET_COLUMN].nunique() < 2:
                warnings.append(
                    f"Split '{split_name}' has only one target class after temporal purging"
                )

        purged_summary = dict(Counter(r.reason for r in purged_records))
        return TemporalSplitResult(
            train=train_df,
            val=val_df,
            test=test_df,
            split_summary=summary,
            purged_records=purged_records,
            purged_summary=purged_summary,
            warnings=warnings,
        )

    @staticmethod
    def _purge_split(
        candidates: pd.DataFrame,
        split_name: str,
        boundary: pd.Timestamp | None,
        overlap_reason: str,
        purged_records: list[PurgedSplitRecord],
    ) -> pd.DataFrame:
        """Retain only rows with valid completed_at strictly before *boundary*."""
        if len(candidates) == 0:
            return candidates.drop(columns=["_pred_ts", "_comp_ts"]).reset_index(drop=True)

        keep_indices: list[int] = []
        for idx, row in candidates.iterrows():
            comp_ts = row["_comp_ts"]
            comp_raw = None if pd.isna(row["completed_at"]) else str(row["completed_at"])
            if pd.isna(comp_ts):
                purged_records.append(
                    PurgedSplitRecord(
                        execution_id=str(row["execution_id"]),
                        original_split=split_name,
                        prediction_time=str(row["prediction_time"]),
                        completed_at=comp_raw,
                        reason="missing_completed_at",
                    )
                )
                continue
            if boundary is not None and comp_ts >= boundary:
                purged_records.append(
                    PurgedSplitRecord(
                        execution_id=str(row["execution_id"]),
                        original_split=split_name,
                        prediction_time=str(row["prediction_time"]),
                        completed_at=comp_raw,
                        reason=overlap_reason,
                    )
                )
                continue
            keep_indices.append(int(idx))

        retained = candidates.loc[keep_indices].drop(columns=["_pred_ts", "_comp_ts"])
        return retained.reset_index(drop=True)

    @staticmethod
    def _summarize_split(split_df: pd.DataFrame, purged_count: int = 0) -> dict[str, Any]:
        """Compute count, positive label balance, purged count, and time boundaries."""
        count = len(split_df)
        if count == 0:
            return {
                "count": 0,
                "positives": 0,
                "positive_ratio": 0.0,
                "purged_count": purged_count,
                "start": None,
                "end": None,
            }

        positives = (
            int((split_df[TARGET_COLUMN] == 1).sum()) if TARGET_COLUMN in split_df.columns else 0
        )
        return {
            "count": count,
            "positives": positives,
            "positive_ratio": round(positives / count, 4),
            "purged_count": purged_count,
            "start": str(split_df["prediction_time"].iloc[0]),
            "end": str(split_df["prediction_time"].iloc[-1]),
        }
