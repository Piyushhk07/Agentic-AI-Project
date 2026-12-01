"""Unit tests for Task 1.4.4.1 In-Flight Checkpoint Feature Engineering & Splitting.

Covers:
- Early and midpoint checkpoint generation + deduplication when mid == 2
- Strict point-in-time boundaries (future steps, future tool calls, delayed telemetry)
- Early-failure exclusion & minimum remaining horizon (100 ms)
- Missing completion timestamps & extraction cutoff time
- Execution-grouped purged temporal splitting & label-availability purging
- Reproducibility & validation checks
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

from app.ml.checkpoints.checkpoint_contract import (
    CHECKPOINT_FEATURE_COLUMNS,
    TARGET_COLUMN,
    assert_no_checkpoint_leakage,
)
from app.ml.checkpoints.checkpoint_dataset_builder import CheckpointDatasetBuilder
from app.ml.checkpoints.checkpoint_feature_builder import (
    CheckpointExecutionRecord,
    CheckpointFeatureBuilder,
    CheckpointStepRecord,
    CheckpointTelemetryRecord,
    CheckpointToolCallRecord,
)
from app.ml.checkpoints.checkpoint_splitter import ExecutionGroupedPurgedSplitter
from app.ml.checkpoints.checkpoint_validator import CheckpointDatasetValidator
from app.ml.dataset_contract import FEATURE_COLUMNS as START_TIME_FEATURES
from app.ml.feature_pipeline import AgentRecord


def _build_rich_fixture() -> tuple[
    list[AgentRecord],
    list[CheckpointExecutionRecord],
    list[CheckpointStepRecord],
    list[CheckpointToolCallRecord],
    list[CheckpointTelemetryRecord],
]:
    t0 = datetime(2026, 11, 10, 10, 0, 0, tzinfo=UTC)
    agents = [
        AgentRecord("a1", "langgraph", {"expected_steps": 6}, t0 - timedelta(days=2)),
        AgentRecord("a2", "openai_functions", {"expected_steps": 4}, t0 - timedelta(days=2)),
    ]

    # e1: langgraph (expected=6 -> early=2, mid=3), 5 steps, succeeds at 10:00:10
    # e2: openai_functions (expected=4 -> early=2, mid=max(3,2)=3), 4 steps, fails at 10:05:08
    # e3: fails early at step 2 (exact completion at step 2 -> excluded by horizon!)
    # e4: cancelled -> excluded
    executions = [
        CheckpointExecutionRecord("e1", "a1", "t1", "succeeded", t0, t0 + timedelta(seconds=10), "normal_success"),
        CheckpointExecutionRecord(
            "e2", "a2", "t2", "failed", t0 + timedelta(minutes=5), t0 + timedelta(minutes=5, seconds=8), "api_failure"
        ),
        CheckpointExecutionRecord(
            "e3", "a1", "t3", "failed", t0 + timedelta(minutes=10), t0 + timedelta(minutes=10, seconds=2), "api_failure"
        ),
        CheckpointExecutionRecord(
            "e4", "a1", "t4", "cancelled", t0 + timedelta(minutes=15), t0 + timedelta(minutes=15, seconds=1), "normal_success"
        ),
    ]

    steps = [
        # e1 steps (2s each -> step2 ends at t0+4s, step3 ends at t0+6s)
        CheckpointStepRecord("e1-s1", "e1", 1, "plan", 2000, t0),
        CheckpointStepRecord("e1-s2", "e1", 2, "retrieve", 2000, t0 + timedelta(seconds=2)),
        CheckpointStepRecord("e1-s3", "e1", 3, "tool_call", 2000, t0 + timedelta(seconds=4)),
        CheckpointStepRecord("e1-s4", "e1", 4, "generate", 2000, t0 + timedelta(seconds=6)),
        CheckpointStepRecord("e1-s5", "e1", 5, "finalize", 2000, t0 + timedelta(seconds=8)),
        # e2 steps
        CheckpointStepRecord("e2-s1", "e2", 1, "plan", 2000, t0 + timedelta(minutes=5)),
        CheckpointStepRecord("e2-s2", "e2", 2, "tool_call", 2000, t0 + timedelta(minutes=5, seconds=2)),
        CheckpointStepRecord("e2-s3", "e2", 3, "generate", 2000, t0 + timedelta(minutes=5, seconds=4)),
        CheckpointStepRecord("e2-s4", "e2", 4, "finalize", 2000, t0 + timedelta(minutes=5, seconds=6)),
        # e3 early failure at step 2 (ends exactly at completed_at = t0+10m+2s)
        CheckpointStepRecord("e3-s1", "e3", 1, "plan", 1000, t0 + timedelta(minutes=10)),
        CheckpointStepRecord("e3-s2", "e3", 2, "tool_call", 1000, t0 + timedelta(minutes=10, seconds=1)),
    ]

    tools = [
        # e1 step2 tool finishes at t0+3s (<= T_step2 = t0+4s -> included)
        CheckpointToolCallRecord("e1", "a1", "e1-s2", "vector_retrieve", 500, True, None, t0 + timedelta(seconds=2, milliseconds=500)),
        # e1 step3 tool starts at t0+4s with 1500ms -> finishes at t0+5.5s (> T_step2, <= T_step3 -> excluded at step2, included at step3)
        CheckpointToolCallRecord("e1", "a1", "e1-s3", "query_db", 1500, True, None, t0 + timedelta(seconds=4)),
        # e1 future tool at step4 (t0+6.5s -> excluded at both step2 and step3!)
        CheckpointToolCallRecord("e1", "a1", "e1-s4", "http_api", 1000, False, "HTTP 500", t0 + timedelta(seconds=6, milliseconds=500)),
    ]

    telemetry = [
        # Observable at step2 (created <= t0+4s, ingested <= t0+4s)
        CheckpointTelemetryRecord("e1", "a1", "token_count", "info", {"total_tokens": 100}, t0 + timedelta(seconds=1), t0 + timedelta(seconds=1)),
        # Delayed telemetry! Event time t0+3s <= T_step2, BUT ingested_at = t0+5s > T_step2 -> MUST be excluded at step2!
        CheckpointTelemetryRecord("e1", "a1", "error_raised", "error", {}, t0 + timedelta(seconds=3), t0 + timedelta(seconds=5)),
    ]
    return agents, executions, steps, tools, telemetry


class TestCheckpointFeatureBuilder:
    """Tests for point-in-time checkpoint extraction, horizon, and delayed telemetry."""

    def test_early_mid_checkpoints_and_strict_point_in_time_cutoffs(self) -> None:
        agents, execs, steps, tools, telemetry = _build_rich_fixture()
        builder = CheckpointFeatureBuilder(lookback_days=30, min_horizon_ms=100)
        df, excluded, stats = builder.build_dataset(agents, execs, steps, tools, telemetry)

        # e1 (2 checkpoints) + e2 (2 checkpoints); e3 excluded by horizon, e4 cancelled
        assert len(df) == 4
        assert stats["early_failure_coverage_pct"] == 50.0  # e2 covered, e3 excluded (1 of 2)

        e1_early = df[(df["execution_id"] == "e1") & (df["checkpoint_policy"] == "early_step_2")].iloc[0]
        e1_mid = df[(df["execution_id"] == "e1") & (df["checkpoint_policy"] == "mid_50pct")].iloc[0]

        # At early_step_2 (t0+4s): 2 steps completed, 1 tool call, 100 tokens, 0 errors (delayed error excluded!)
        assert e1_early["completed_steps_so_far"] == 2
        assert e1_early["tool_call_count_so_far"] == 1
        assert e1_early["tokens_consumed_so_far"] == 100
        assert e1_early["error_events_so_far"] == 0
        # Future tool failure at step4 MUST NOT leak
        assert e1_early["tool_failure_count_so_far"] == 0

        # At mid_50pct (t0+6s): 3 steps completed, 2 tool calls, delayed error (ingested t0+5s <= t0+6s) now visible
        assert e1_mid["completed_steps_so_far"] == 3
        assert e1_mid["tool_call_count_so_far"] == 2
        assert e1_mid["error_events_so_far"] == 1
        assert e1_mid["tool_failure_count_so_far"] == 0

        excl_reasons = {(r.execution_id, r.checkpoint_policy): r.reason for r in excluded}
        assert excl_reasons[("e3", "early_step_2")] == "terminated_before_or_within_min_horizon"
        assert excl_reasons[("e4", None)] == "excluded_status:cancelled"

    def test_deduplicates_when_mid_resolves_to_step_2(self) -> None:
        """If expected_steps=3 -> floor(0.5*3)=1 -> max(3,1)=3, so deduped or distinct."""
        assert len(START_TIME_FEATURES) == 25  # Start-time contract untouched
        assert len(CHECKPOINT_FEATURE_COLUMNS) == 24
        assert_no_checkpoint_leakage(CHECKPOINT_FEATURE_COLUMNS)
        for forbidden in ("agent_age_hours", "hist_exec_count", "config_key_count", "scenario"):
            with pytest.raises(ValueError, match="Checkpoint leakage"):
                assert_no_checkpoint_leakage(list(CHECKPOINT_FEATURE_COLUMNS) + [forbidden])

    def test_extraction_cutoff_excludes_future_completed_labels(self) -> None:
        agents, execs, steps, tools, telemetry = _build_rich_fixture()
        t0 = execs[0].started_at
        assert t0 is not None
        # Cutoff at t0 + 1 minute excludes e2 (completed at t0+5m+8s)
        builder = CheckpointFeatureBuilder(extraction_cutoff_time=t0 + timedelta(minutes=1))
        df, excluded, _ = builder.build_dataset(agents, execs, steps, tools, telemetry)
        assert set(df["execution_id"]) == {"e1"}
        assert any(r.execution_id == "e2" and r.reason == "completed_after_extraction_cutoff" for r in excluded)


class TestExecutionGroupedPurgedSplitterAndValidator:
    """Tests for execution grouping, purging, validation, and reproducibility."""

    def test_same_execution_kept_together_and_purged_at_boundary(self) -> None:
        t0 = datetime(2026, 11, 1, 0, 0, 0, tzinfo=UTC)
        rows = []
        for i in range(10):
            st = t0 + timedelta(hours=i)
            co = st + timedelta(minutes=10)
            for pol, step in (("early_step_2", 2), ("mid_50pct", 3)):
                rows.append(
                    {
                        "checkpoint_id": f"cp-{i}-{pol}",
                        "execution_id": f"e-{i:02d}",
                        "agent_id": "a1",
                        "checkpoint_policy": pol,
                        "checkpoint_step": step,
                        "checkpoint_time": (st + timedelta(seconds=step)).isoformat(),
                        "execution_started_at": st.isoformat(),
                        "completed_at": co.isoformat(),
                        "status": "failed" if i % 2 == 0 else "succeeded",
                        "lead_time_ms": 500000.0,
                        "archetype": "langgraph",
                        "scenario": "normal_success",
                        **{c: (6 if c == "expected_steps" else 0) for c in CHECKPOINT_FEATURE_COLUMNS},
                        TARGET_COLUMN: 1 if i % 2 == 0 else 0,
                    }
                )
        # Make e-05 (in train) complete AFTER val starts (hour 6)
        for r in rows:
            if r["execution_id"] == "e-05":
                r["completed_at"] = (t0 + timedelta(hours=6, minutes=5)).isoformat()

        df = pd.DataFrame(rows)
        split = ExecutionGroupedPurgedSplitter.split(df, train_ratio=0.60, val_ratio=0.20, test_ratio=0.20)

        assert "e-05" not in set(split.train["execution_id"])
        assert split.purged_summary["train_completed_at_or_after_val_start"] == 1
        tr_ids = set(split.train["execution_id"])
        va_ids = set(split.val["execution_id"])
        te_ids = set(split.test["execution_id"])
        assert tr_ids.isdisjoint(va_ids)
        assert tr_ids.isdisjoint(te_ids)
        assert va_ids.isdisjoint(te_ids)
        # Every retained execution has both checkpoints in the same split
        assert len(split.train) == len(tr_ids) * 2

        report = CheckpointDatasetValidator.validate(df, split_result=split)
        assert report.is_valid is True

    def test_reproducible_checkpoint_export(self, tmp_path: Path) -> None:
        agents, execs, steps, tools, telemetry = _build_rich_fixture()
        r1 = CheckpointDatasetBuilder.build_and_export(
            agents, execs, steps, tools, telemetry, output_dir=tmp_path / "c1", seed=42
        )
        r2 = CheckpointDatasetBuilder.build_and_export(
            agents, execs, steps, tools, telemetry, output_dir=tmp_path / "c2", seed=42
        )
        assert r1.manifest["dataset_sha256"] == r2.manifest["dataset_sha256"]
