"""Unit tests for Task 1.4.1 ML Dataset Design & Feature Engineering Pipeline.

Covers:
- Feature extraction across all 5 categories
- Point-in-time correctness (no future execution/tool/telemetry leakage)
- Target label generation and excluded statuses (cancelled/pending/running)
- Missing value handling (missing agent, NULL latency, malformed tokens)
- Duplicate detection
- Temporal train/validation/test splitting
- Data leakage assertions and DatasetValidator quality checks
- Dataset reproducibility (deterministic CSV & SHA-256)
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from app.ml.dataset_builder import DatasetBuilder
from app.ml.dataset_contract import (
    FEATURE_COLUMNS,
    PROHIBITED_LEAKAGE_COLUMNS,
    TARGET_COLUMN,
)
from app.ml.dataset_splitter import TemporalDatasetSplitter
from app.ml.dataset_validator import DatasetValidator
from app.ml.feature_pipeline import (
    AgentRecord,
    ExecutionRecord,
    PointInTimeFeatureBuilder,
    TelemetryEventRecord,
    ToolCallRecord,
    assert_no_leakage,
)


def _base_fixtures() -> tuple[
    list[AgentRecord],
    list[ExecutionRecord],
    list[ToolCallRecord],
    list[TelemetryEventRecord],
]:
    """Create a deterministic, multi-execution synthetic fixture spanning 4 hours."""
    t0 = datetime(2026, 11, 1, 10, 0, 0, tzinfo=UTC)
    agents = [
        AgentRecord(
            agent_id="agent-1",
            type="langgraph",
            config={"expected_steps": 5, "model": "qwen2.5:1.5b"},
            created_at=t0 - timedelta(hours=10),
        )
    ]

    # e1 (succeeded): 10:00 -> 10:05
    # e2 (failed):    10:10 -> 10:15
    # e3 (timeout):   10:20 -> 10:25
    # e4 (cancelled): 10:22 -> 10:23 (must be excluded from supervised rows)
    # e5 (running):   10:24 -> None  (must be excluded, still active at e6=10:30)
    # e6 (succeeded): 10:30 -> 10:32
    executions = [
        ExecutionRecord("e1", "agent-1", "t1", "succeeded", t0, t0 + timedelta(minutes=5)),
        ExecutionRecord(
            "e2",
            "agent-1",
            "t2",
            "failed",
            t0 + timedelta(minutes=10),
            t0 + timedelta(minutes=15),
        ),
        ExecutionRecord(
            "e3",
            "agent-1",
            "t3",
            "timeout",
            t0 + timedelta(minutes=20),
            t0 + timedelta(minutes=25),
        ),
        ExecutionRecord(
            "e4",
            "agent-1",
            "t4",
            "cancelled",
            t0 + timedelta(minutes=22),
            t0 + timedelta(minutes=23),
        ),
        ExecutionRecord("e5", "agent-1", "t5", "running", t0 + timedelta(minutes=24), None),
        ExecutionRecord(
            "e6",
            "agent-1",
            "t6",
            "succeeded",
            t0 + timedelta(minutes=30),
            t0 + timedelta(minutes=32),
        ),
    ]

    tool_calls = [
        ToolCallRecord("e1", "agent-1", "search", 100, True, None, t0 + timedelta(minutes=1)),
        ToolCallRecord("e1", "agent-1", "calc", None, True, None, t0 + timedelta(minutes=2)),
        ToolCallRecord(
            "e2",
            "agent-1",
            "search",
            500,
            False,
            "Tool timeout after 500ms",
            t0 + timedelta(minutes=11),
        ),
        # Future tool call on e6 (at 10:31) — must NOT be included when predicting e6 at 10:30
        ToolCallRecord(
            "e6",
            "agent-1",
            "future_tool",
            9999,
            False,
            "timeout",
            t0 + timedelta(minutes=31),
        ),
    ]

    telemetry = [
        TelemetryEventRecord(
            "e1", "agent-1", "token_count", "info", {"total_tokens": 200}, t0 + timedelta(minutes=1)
        ),
        TelemetryEventRecord(
            "e2", "agent-1", "rate_limit_hit", "error", {}, t0 + timedelta(minutes=12)
        ),
        TelemetryEventRecord(
            "e2",
            "agent-1",
            "token_count",
            "warning",
            {"total_tokens": "bad_val"},
            t0 + timedelta(minutes=13),
        ),
        # Future telemetry on e6 (at 10:31) — must NOT leak into e6 at 10:30
        TelemetryEventRecord(
            "e6",
            "agent-1",
            "error_raised",
            "critical",
            {"total_tokens": 99999},
            t0 + timedelta(minutes=31),
        ),
    ]
    return agents, executions, tool_calls, telemetry


class TestPointInTimeFeatureBuilder:
    """Tests for PointInTimeFeatureBuilder and leakage prevention."""

    def test_target_labels_and_excluded_statuses(self) -> None:
        """succeeded->0, failed/timeout->1, cancelled/running->excluded."""
        agents, executions, tool_calls, telemetry = _base_fixtures()
        builder = PointInTimeFeatureBuilder(lookback_days=30)
        df, excluded = builder.build_dataset(agents, executions, tool_calls, telemetry)

        assert list(df["execution_id"]) == ["e1", "e2", "e3", "e6"]
        assert list(df[TARGET_COLUMN]) == [0, 1, 1, 0]

        excluded_map = {r.execution_id: r.reason for r in excluded}
        assert excluded_map["e4"] == "excluded_status:cancelled"
        assert excluded_map["e5"] == "excluded_status:running"

    def test_point_in_time_historical_isolation(self) -> None:
        """e1 has zero prior history; e6 sees e1..e3 but NOT e6's own future calls."""
        agents, executions, tool_calls, telemetry = _base_fixtures()
        builder = PointInTimeFeatureBuilder(lookback_days=30)
        df, _ = builder.build_dataset(agents, executions, tool_calls, telemetry)

        row_e1 = df[df["execution_id"] == "e1"].iloc[0]
        assert row_e1["hist_exec_count"] == 0
        assert row_e1["hist_tool_call_count"] == 0
        assert row_e1["hist_telemetry_event_count"] == 0
        assert row_e1["agent_type_code"] == 0  # langgraph
        assert row_e1["config_key_count"] == 2
        assert row_e1["config_has_expected_steps"] == 1
        assert row_e1["hour_of_day_utc"] == 10

        row_e6 = df[df["execution_id"] == "e6"].iloc[0]
        # e1, e2, e3 completed before 10:30 (e4 cancelled, e5 running)
        assert row_e6["hist_exec_count"] == 3
        assert row_e6["hist_success_rate"] == pytest.approx(1 / 3, abs=1e-4)
        assert row_e6["hist_failure_rate"] == pytest.approx(2 / 3, abs=1e-4)
        assert row_e6["hist_timeout_rate"] == pytest.approx(1 / 3, abs=1e-4)
        # e5 (started 10:24, completed_at=None) is concurrent at e6's start (10:30)
        assert row_e6["concurrent_executions_at_start"] == 1
        # Only e1 & e2 tool calls occurred before 10:30 (3 calls, 2 unique tools: search, calc)
        assert row_e6["hist_tool_call_count"] == 3
        assert row_e6["hist_unique_tools_count"] == 2
        assert row_e6["hist_tool_avg_latency_ms"] == pytest.approx(300.0, abs=0.01)
        assert row_e6["hist_tool_timeout_rate"] == pytest.approx(1 / 3, abs=1e-4)
        # Only e1 & e2 telemetry events occurred before 10:30 (3 events, 1 rate_limit_hit, 1 valid token=200)
        assert row_e6["hist_telemetry_event_count"] == 3
        assert row_e6["hist_rate_limit_count"] == 1
        assert row_e6["hist_avg_tokens_per_event"] == pytest.approx(200.0, abs=0.01)

    def test_duplicate_execution_ids_are_excluded(self) -> None:
        """Duplicate execution_id rows are excluded and recorded."""
        agents, executions, tool_calls, telemetry = _base_fixtures()
        dup = ExecutionRecord(
            "e1", "agent-1", "t1-dup", "failed", executions[0].started_at, executions[0].completed_at
        )
        builder = PointInTimeFeatureBuilder()
        df, excluded = builder.build_dataset(agents, executions + [dup], tool_calls, telemetry)

        assert len(df[df["execution_id"] == "e1"]) == 1
        assert any(r.execution_id == "e1" and r.reason == "duplicate_execution_id" for r in excluded)

    def test_missing_agent_and_empty_dataset_handled(self) -> None:
        """Unknown agent defaults safely; empty input returns valid empty DataFrame."""
        builder = PointInTimeFeatureBuilder()
        empty_df, empty_excl = builder.build_dataset([], [], [], [])
        assert len(empty_df) == 0
        assert empty_excl == []

        t0 = datetime(2026, 11, 1, 12, 0, 0, tzinfo=UTC)
        ex = ExecutionRecord("e-orphan", "missing-agent", "t", "succeeded", t0, t0 + timedelta(seconds=5))
        df, _ = builder.build_dataset([], [ex], [], [])
        assert df.iloc[0]["agent_type_code"] == -1
        assert df.iloc[0]["agent_age_hours"] == 0.0

    def test_in_flight_execution_and_in_flight_tool_do_not_leak_outcomes(self) -> None:
        """Executions/tool calls started before T but finishing after T must not leak."""
        t0 = datetime(2026, 11, 1, 10, 0, 0, tzinfo=UTC)
        agents = [AgentRecord("a1", "langgraph", {}, t0 - timedelta(hours=5))]
        # ex_inflight starts at 10:00 and FAILS at 10:10
        # ex_target starts at 10:05 (while ex_inflight is still running!)
        ex_inflight = ExecutionRecord(
            "e-inflight", "a1", "t-inf", "failed", t0, t0 + timedelta(minutes=10)
        )
        ex_target = ExecutionRecord(
            "e-target", "a1", "t-tgt", "succeeded", t0 + timedelta(minutes=5), t0 + timedelta(minutes=7)
        )
        # Tool call started at 10:04:50 with 20s latency -> finishes at 10:05:10 (AFTER ex_target starts!)
        tc_inflight = ToolCallRecord(
            "e-inflight",
            "a1",
            "slow_tool",
            20_000,
            False,
            "timeout",
            t0 + timedelta(minutes=4, seconds=50),
        )

        builder = PointInTimeFeatureBuilder()
        df, _ = builder.build_dataset(agents, [ex_inflight, ex_target], [tc_inflight], [])
        row_target = df[df["execution_id"] == "e-target"].iloc[0]

        # At 10:05, ex_inflight is active concurrently, but its eventual failure is NOT known
        assert row_target["concurrent_executions_at_start"] == 1
        assert row_target["hist_exec_count"] == 0
        assert row_target["hist_failure_rate"] == 0.0
        # Tool call started at 10:04:50 finishes at 10:05:10 > 10:05:00 -> MUST NOT leak!
        assert row_target["hist_tool_call_count"] == 0
        assert row_target["hist_tool_timeout_rate"] == 0.0

    @pytest.mark.asyncio
    async def test_load_records_from_db_raises_on_max_executions_truncation(self) -> None:
        """DatasetBuilder.load_records_from_db raises ValueError instead of silently truncating."""
        from unittest.mock import AsyncMock, MagicMock

        db = AsyncMock()
        agents_res = MagicMock()
        agents_res.scalars.return_value.all.return_value = []
        # Return 3 rows when max_executions=2 (limit was max_executions + 1 = 3)
        execs_res = MagicMock()
        execs_res.scalars.return_value.all.return_value = [MagicMock(), MagicMock(), MagicMock()]
        db.execute.side_effect = [agents_res, execs_res]

        with pytest.raises(ValueError, match="exceeds max_executions=2"):
            await DatasetBuilder.load_records_from_db(db=db, max_executions=2)


class TestLeakageAndValidation:
    """Tests for automated leakage checks and DatasetValidator."""

    def test_assert_no_leakage_rejects_prohibited_columns(self) -> None:
        """assert_no_leakage raises ValueError if any prohibited column is present."""
        assert_no_leakage(FEATURE_COLUMNS)
        for col in ("status", "completed_at", "duration_ms", "target_will_fail"):
            assert col in PROHIBITED_LEAKAGE_COLUMNS
            with pytest.raises(ValueError, match="Data leakage detected"):
                assert_no_leakage(list(FEATURE_COLUMNS) + [col])

    def test_validator_passes_clean_dataset_and_reports_stats(self) -> None:
        """DatasetValidator reports is_valid=True and accurate counts on clean dataset."""
        agents, executions, tool_calls, telemetry = _base_fixtures()
        builder = PointInTimeFeatureBuilder()
        df, excluded = builder.build_dataset(agents, executions, tool_calls, telemetry)

        report = DatasetValidator.validate(df, excluded=excluded)
        assert report.is_valid is True
        assert report.eligible_executions == 4
        assert report.successful_executions == 2
        assert report.failed_executions == 2
        assert report.positive_class_ratio == 0.5
        assert report.feature_count == len(FEATURE_COLUMNS)
        assert report.duplicate_execution_ids == 0
        assert report.excluded_execution_count == 2
        assert report.leakage_columns_detected == []

    def test_validator_catches_inf_missing_duplicates_and_bad_target(self) -> None:
        """DatasetValidator catches infinite values, NaNs, duplicates, and invalid targets."""
        agents, executions, tool_calls, telemetry = _base_fixtures()
        builder = PointInTimeFeatureBuilder()
        df, _ = builder.build_dataset(agents, executions, tool_calls, telemetry)

        corrupted = pd.concat([df, df.iloc[[0]]], ignore_index=True)
        corrupted.loc[0, "hist_avg_duration_ms"] = np.inf
        corrupted.loc[1, "hist_exec_count"] = np.nan
        corrupted.loc[2, TARGET_COLUMN] = 99

        report = DatasetValidator.validate(corrupted)
        assert report.is_valid is False
        assert report.duplicate_execution_ids == 1
        assert report.invalid_target_count == 1
        assert "hist_avg_duration_ms" in report.infinite_value_counts
        assert "hist_exec_count" in report.missing_value_counts


class TestTemporalSplitterAndReproducibility:
    """Tests for TemporalDatasetSplitter and DatasetBuilder.build_and_export."""

    def test_chronological_splitting_and_disjoint_ids(self) -> None:
        """Train/val/test splits are strictly chronological with no execution_id overlap."""
        t0 = datetime(2026, 11, 1, 0, 0, 0, tzinfo=UTC)
        agents = [AgentRecord("a1", "react", {}, t0 - timedelta(days=1))]
        execs = [
            ExecutionRecord(
                f"e-{i:02d}",
                "a1",
                f"t-{i}",
                "failed" if i % 5 == 0 else "succeeded",
                t0 + timedelta(minutes=i * 10),
                t0 + timedelta(minutes=i * 10 + 2),
            )
            for i in range(20)
        ]
        builder = PointInTimeFeatureBuilder()
        df, _ = builder.build_dataset(agents, execs, [], [])

        split = TemporalDatasetSplitter.split(df, train_ratio=0.70, val_ratio=0.15, test_ratio=0.15)
        assert len(split.train) == 14
        assert len(split.val) == 3
        assert len(split.test) == 3

        assert pd.to_datetime(split.train["prediction_time"]).max() < pd.to_datetime(
            split.val["prediction_time"]
        ).min()
        assert pd.to_datetime(split.val["prediction_time"]).max() < pd.to_datetime(
            split.test["prediction_time"]
        ).min()

        assert set(split.train["execution_id"]).isdisjoint(set(split.val["execution_id"]))
        assert set(split.val["execution_id"]).isdisjoint(set(split.test["execution_id"]))

    def test_build_and_export_is_reproducible(self, tmp_path: Path) -> None:
        """Two exports from identical inputs produce identical dataset SHA-256 hashes."""
        agents, executions, tool_calls, telemetry = _base_fixtures()
        out1 = tmp_path / "run1"
        out2 = tmp_path / "run2"

        res1 = DatasetBuilder.build_and_export(
            agents, executions, tool_calls, telemetry, output_dir=out1, seed=42
        )
        res2 = DatasetBuilder.build_and_export(
            agents, executions, tool_calls, telemetry, output_dir=out2, seed=42
        )

        assert res1.manifest["dataset_sha256"] == res2.manifest["dataset_sha256"]
        assert (out1 / "dataset.csv").exists()
        assert (out1 / "train.csv").exists()
        assert (out1 / "val.csv").exists()
        assert (out1 / "test.csv").exists()
        assert (out1 / "manifest.json").exists()
        assert (out1 / "quality_report.json").exists()

    def test_purges_train_and_val_executions_crossing_boundaries(self) -> None:
        """Train/val rows completing at or after next split start are purged and never moved."""
        t0 = datetime(2026, 11, 1, 0, 0, 0, tzinfo=UTC)
        # 10 rows -> initial indices: train=[0..6], val=[7..7], test=[8..9]
        # Let's use 10 rows with 0.6/0.2/0.2 -> train=6 (0..5), val=2 (6..7), test=2 (8..9)
        rows = []
        for i in range(10):
            pred = t0 + timedelta(hours=i)
            comp = pred + timedelta(minutes=10)
            rows.append(
                {
                    "execution_id": f"e-{i:02d}",
                    "prediction_time": pred.isoformat(),
                    "completed_at": comp.isoformat(),
                    TARGET_COLUMN: 1 if i % 2 == 0 else 0,
                }
            )

        # e-02: long-running train execution completing inside test (hour 9)
        rows[2]["completed_at"] = (t0 + timedelta(hours=9)).isoformat()
        # e-05: train execution completing EXACTLY at val_boundary (hour 6) -> must be purged!
        rows[5]["completed_at"] = (t0 + timedelta(hours=6)).isoformat()
        # e-06: val execution completing after test_boundary (hour 8.5) -> must be purged!
        rows[6]["completed_at"] = (t0 + timedelta(hours=8, minutes=30)).isoformat()
        # e-07: val execution completing EXACTLY at test_boundary (hour 8) -> must be purged!
        rows[7]["completed_at"] = (t0 + timedelta(hours=8)).isoformat()

        df = pd.DataFrame(rows)
        split = TemporalDatasetSplitter.split(df, train_ratio=0.60, val_ratio=0.20, test_ratio=0.20)

        assert list(split.train["execution_id"]) == ["e-00", "e-01", "e-03", "e-04"]
        assert len(split.val) == 0  # both e-06 and e-07 purged
        assert list(split.test["execution_id"]) == ["e-08", "e-09"]

        purged_by_id = {r.execution_id: r for r in split.purged_records}
        assert purged_by_id["e-02"].reason == "train_completed_at_or_after_val_start"
        assert purged_by_id["e-05"].reason == "train_completed_at_or_after_val_start"
        assert purged_by_id["e-06"].reason == "val_completed_at_or_after_test_start"
        assert purged_by_id["e-07"].reason == "val_completed_at_or_after_test_start"
        assert "Split 'val' is empty after temporal purging" in split.warnings
        assert split.split_summary["train"]["purged_count"] == 2
        assert split.split_summary["val"]["purged_count"] == 2

    def test_purges_missing_completed_at_and_reports_class_distribution(self) -> None:
        """Missing completed_at in train/val is purged; class balance & warnings reported."""
        t0 = datetime(2026, 11, 1, 0, 0, 0, tzinfo=UTC)
        rows = []
        for i in range(10):
            pred = t0 + timedelta(hours=i)
            rows.append(
                {
                    "execution_id": f"e-{i:02d}",
                    "prediction_time": pred.isoformat(),
                    "completed_at": (pred + timedelta(minutes=5)).isoformat(),
                    TARGET_COLUMN: 1 if i in (0, 6, 8) else 0,
                }
            )
        # Missing completed_at on positive train example e-00
        rows[0]["completed_at"] = None

        df = pd.DataFrame(rows)
        split = TemporalDatasetSplitter.split(df, train_ratio=0.60, val_ratio=0.20, test_ratio=0.20)

        assert "e-00" not in set(split.train["execution_id"])
        assert any(
            r.execution_id == "e-00" and r.reason == "missing_completed_at"
            for r in split.purged_records
        )
        # Train now has 0 positives -> single-class warning reported
        assert split.split_summary["train"]["positives"] == 0
        assert split.split_summary["train"]["positive_ratio"] == 0.0
        assert any("train" in w and "one target class" in w for w in split.warnings)

    def test_small_datasets_and_deterministic_purged_reproducibility(self) -> None:
        """Empty and tiny (1-3 row) datasets split safely; repeated runs are identical."""
        empty_df = pd.DataFrame(columns=["execution_id", "prediction_time", "completed_at", TARGET_COLUMN])
        empty_split = TemporalDatasetSplitter.split(empty_df)
        assert len(empty_split.train) == 0
        assert "Empty dataset: 0 rows in all splits" in empty_split.warnings

        t0 = datetime(2026, 11, 1, 0, 0, 0, tzinfo=UTC)
        tiny_df = pd.DataFrame(
            [
                {
                    "execution_id": "b",
                    "prediction_time": t0.isoformat(),
                    "completed_at": (t0 + timedelta(minutes=1)).isoformat(),
                    TARGET_COLUMN: 0,
                },
                {
                    "execution_id": "a",
                    "prediction_time": t0.isoformat(),
                    "completed_at": (t0 + timedelta(minutes=1)).isoformat(),
                    TARGET_COLUMN: 1,
                },
                {
                    "execution_id": "c",
                    "prediction_time": (t0 + timedelta(minutes=5)).isoformat(),
                    "completed_at": (t0 + timedelta(minutes=6)).isoformat(),
                    TARGET_COLUMN: 0,
                },
            ]
        )
        s1 = TemporalDatasetSplitter.split(tiny_df)
        s2 = TemporalDatasetSplitter.split(tiny_df)
        # Equal prediction_time sorted deterministically by execution_id ('a' before 'b')
        assert list(s1.train["execution_id"]) == ["a", "b"]
        assert s1.split_summary == s2.split_summary
        assert s1.purged_records == s2.purged_records

