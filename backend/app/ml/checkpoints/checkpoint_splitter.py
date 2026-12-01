"""Execution-Grouped Purged Temporal Splitter for Checkpoint Datasets.

Groups checkpoint rows by `execution_id`, sorts unique executions chronologically
by `(execution_started_at, execution_id)`, splits 70/15/15 by execution, and
purges training/validation executions whose `completed_at` is not strictly
earlier than the next split's earliest `execution_started_at`.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from app.ml.checkpoints.checkpoint_contract import TARGET_COLUMN


@dataclass(frozen=True)
class PurgedCheckpointExecution:
    """Audit record for an execution (and its checkpoints) purged at a split boundary."""

    execution_id: str
    original_split: str
    execution_started_at: str
    completed_at: str | None
    checkpoint_count: int
    reason: str


@dataclass(frozen=True)
class CheckpointSplitResult:
    """Container for execution-grouped purged checkpoint splits and summaries."""

    train: pd.DataFrame
    val: pd.DataFrame
    test: pd.DataFrame
    split_summary: dict[str, dict[str, Any]]
    purged_executions: list[PurgedCheckpointExecution] = field(default_factory=list)
    purged_summary: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


class ExecutionGroupedPurgedSplitter:
    """Chronological execution-grouped purged splitter for checkpoint datasets."""

    @staticmethod
    def split(
        df: pd.DataFrame,
        train_ratio: float = 0.70,
        val_ratio: float = 0.15,
        test_ratio: float = 0.15,
    ) -> CheckpointSplitResult:
        """Split checkpoint rows by `execution_id` with completed_at purging."""
        if abs((train_ratio + val_ratio + test_ratio) - 1.0) > 1e-6:
            raise ValueError("train_ratio + val_ratio + test_ratio must equal 1.0")
        for req_col in ("checkpoint_id", "execution_id", "execution_started_at", "completed_at"):
            if req_col not in df.columns:
                raise ValueError(f"DataFrame must contain '{req_col}'")

        if len(df) == 0:
            empty = df.copy()
            zero_summary = {
                "execution_count": 0,
                "checkpoint_count": 0,
                "checkpoint_positives": 0,
                "checkpoint_positive_ratio": 0.0,
                "purged_executions": 0,
                "start": None,
                "end": None,
            }
            return CheckpointSplitResult(
                train=empty.copy(),
                val=empty.copy(),
                test=empty.copy(),
                split_summary={
                    "train": dict(zero_summary),
                    "val": dict(zero_summary),
                    "test": dict(zero_summary),
                },
                warnings=["Empty checkpoint dataset"],
            )

        # Build execution-level table sorted deterministically by (execution_started_at, execution_id)
        exec_df = (
            df.groupby("execution_id", as_index=False)
            .agg(
                execution_started_at=("execution_started_at", "first"),
                completed_at=("completed_at", "first"),
                checkpoint_count=("checkpoint_id", "count"),
            )
            .copy()
        )
        exec_df["_start_ts"] = pd.to_datetime(exec_df["execution_started_at"], utc=True)
        exec_df["_comp_ts"] = pd.to_datetime(exec_df["completed_at"], utc=True, errors="coerce")
        exec_df = exec_df.sort_values(
            by=["_start_ts", "execution_id"], ascending=[True, True]
        ).reset_index(drop=True)

        n_exec = len(exec_df)
        train_end = int(n_exec * train_ratio)
        val_end = train_end + int(n_exec * val_ratio)
        if n_exec >= 3 and train_end == 0:
            train_end = 1
        if n_exec >= 3 and val_end <= train_end:
            val_end = min(n_exec - 1, train_end + 1)

        train_cand = exec_df.iloc[:train_end].copy()
        val_cand = exec_df.iloc[train_end:val_end].copy()
        test_cand = exec_df.iloc[val_end:].copy()

        val_boundary = (
            val_cand["_start_ts"].min()
            if len(val_cand) > 0
            else (test_cand["_start_ts"].min() if len(test_cand) > 0 else None)
        )
        test_boundary = test_cand["_start_ts"].min() if len(test_cand) > 0 else None

        purged: list[PurgedCheckpointExecution] = []
        train_exec_ids = ExecutionGroupedPurgedSplitter._purge_execs(
            train_cand, "train", val_boundary, "train_completed_at_or_after_val_start", purged
        )
        val_exec_ids = ExecutionGroupedPurgedSplitter._purge_execs(
            val_cand, "val", test_boundary, "val_completed_at_or_after_test_start", purged
        )
        test_exec_ids = set(test_cand["execution_id"].astype(str))

        if (
            (train_exec_ids & val_exec_ids)
            or (train_exec_ids & test_exec_ids)
            or (val_exec_ids & test_exec_ids)
        ):
            raise ValueError("Execution ID overlap detected across checkpoint splits")

        work = df.copy()
        work["_cp_ts"] = pd.to_datetime(work["checkpoint_time"], utc=True)
        work = work.sort_values(by=["_cp_ts", "checkpoint_id"]).drop(columns=["_cp_ts"])

        train_df = work[work["execution_id"].isin(train_exec_ids)].reset_index(drop=True)
        val_df = work[work["execution_id"].isin(val_exec_ids)].reset_index(drop=True)
        test_df = work[work["execution_id"].isin(test_exec_ids)].reset_index(drop=True)

        summary = {
            "train": ExecutionGroupedPurgedSplitter._summarize(
                train_df, purged_execs=sum(1 for p in purged if p.original_split == "train")
            ),
            "val": ExecutionGroupedPurgedSplitter._summarize(
                val_df, purged_execs=sum(1 for p in purged if p.original_split == "val")
            ),
            "test": ExecutionGroupedPurgedSplitter._summarize(test_df, purged_execs=0),
        }

        warnings: list[str] = []
        for sname, sdf in (("train", train_df), ("val", val_df), ("test", test_df)):
            if len(sdf) == 0:
                warnings.append(f"Split '{sname}' is empty after execution-grouped purging")
            elif TARGET_COLUMN in sdf.columns and sdf[TARGET_COLUMN].nunique() < 2:
                warnings.append(f"Split '{sname}' has only one target class after purging")

        purged_summary = dict(Counter(p.reason for p in purged))
        return CheckpointSplitResult(
            train=train_df,
            val=val_df,
            test=test_df,
            split_summary=summary,
            purged_executions=purged,
            purged_summary=purged_summary,
            warnings=warnings,
        )

    @staticmethod
    def _purge_execs(
        cand: pd.DataFrame,
        split_name: str,
        boundary: pd.Timestamp | None,
        overlap_reason: str,
        purged: list[PurgedCheckpointExecution],
    ) -> set[str]:
        kept: set[str] = set()
        for _, row in cand.iterrows():
            comp_ts = row["_comp_ts"]
            comp_raw = None if pd.isna(row["completed_at"]) else str(row["completed_at"])
            eid = str(row["execution_id"])
            if pd.isna(comp_ts):
                purged.append(
                    PurgedCheckpointExecution(
                        execution_id=eid,
                        original_split=split_name,
                        execution_started_at=str(row["execution_started_at"]),
                        completed_at=comp_raw,
                        checkpoint_count=int(row["checkpoint_count"]),
                        reason="missing_completed_at",
                    )
                )
                continue
            if boundary is not None and comp_ts >= boundary:
                purged.append(
                    PurgedCheckpointExecution(
                        execution_id=eid,
                        original_split=split_name,
                        execution_started_at=str(row["execution_started_at"]),
                        completed_at=comp_raw,
                        checkpoint_count=int(row["checkpoint_count"]),
                        reason=overlap_reason,
                    )
                )
                continue
            kept.add(eid)
        return kept

    @staticmethod
    def _summarize(split_df: pd.DataFrame, purged_execs: int = 0) -> dict[str, Any]:
        cp_count = len(split_df)
        if cp_count == 0:
            return {
                "execution_count": 0,
                "checkpoint_count": 0,
                "checkpoint_positives": 0,
                "checkpoint_positive_ratio": 0.0,
                "purged_executions": purged_execs,
                "start": None,
                "end": None,
            }
        positives = int((split_df[TARGET_COLUMN] == 1).sum())
        exec_count = int(split_df["execution_id"].nunique())
        return {
            "execution_count": exec_count,
            "checkpoint_count": cp_count,
            "checkpoint_positives": positives,
            "checkpoint_positive_ratio": round(positives / cp_count, 4),
            "purged_executions": purged_execs,
            "start": str(split_df["execution_started_at"].min()),
            "end": str(split_df["execution_started_at"].max()),
        }

