"""Unit tests for MetricsService.

All external dependencies (AsyncSession, Redis) are mocked.
Tests verify correct computation of execution counts, latency percentiles,
tool metrics, and telemetry statistics.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

# ---------------------------------------------------------------------------
# Helpers to build lightweight mock query results
# ---------------------------------------------------------------------------


def _make_row(**kwargs: Any) -> MagicMock:
    """Return a MagicMock that exposes attributes matching kwargs."""
    row = MagicMock()
    for k, v in kwargs.items():
        setattr(row, k, v)
    return row


def _mock_db_with_one_row(row: MagicMock) -> AsyncMock:
    """Return a mock AsyncSession whose execute().one() returns *row*."""
    db = AsyncMock()
    result = MagicMock()
    result.one.return_value = row
    db.execute.return_value = result
    return db


def _mock_db_with_all_rows(rows: list[MagicMock]) -> AsyncMock:
    """Return a mock AsyncSession whose execute().all() returns *rows*."""
    db = AsyncMock()
    result = MagicMock()
    result.all.return_value = rows
    db.execute.return_value = result
    return db


# ---------------------------------------------------------------------------
# ExecutionCountsResponse
# ---------------------------------------------------------------------------


class TestGetExecutionCounts:
    """Tests for MetricsService.get_execution_counts()."""

    @pytest.mark.asyncio
    async def test_empty_db_returns_zero_counts(self) -> None:
        """Zero rows in DB → all counts zero, rates 0.0."""
        from app.services.observability.metrics_service import MetricsService

        row = _make_row(
            total=0, succeeded=0, failed=0, timed_out=0,
            cancelled=0, pending=0, running=0,
        )
        db = _mock_db_with_one_row(row)
        result = await MetricsService.get_execution_counts(db, window="5m")

        assert result.total == 0
        assert result.succeeded == 0
        assert result.failed == 0
        assert result.timed_out == 0
        assert result.success_rate == 0.0
        assert result.failure_rate == 0.0
        assert result.window == "5m"

    @pytest.mark.asyncio
    async def test_mixed_statuses_compute_correct_rates(self) -> None:
        """Mixed terminal statuses → correct success_rate and failure_rate."""
        from app.services.observability.metrics_service import MetricsService

        row = _make_row(
            total=10, succeeded=7, failed=2, timed_out=1,
            cancelled=0, pending=0, running=0,
        )
        db = _mock_db_with_one_row(row)
        result = await MetricsService.get_execution_counts(db, window="1h")

        assert result.total == 10
        assert result.succeeded == 7
        # terminal = 7+2+1+0 = 10
        assert result.success_rate == pytest.approx(7 / 10, abs=1e-4)
        # failure = failed + timed_out = 3
        assert result.failure_rate == pytest.approx(3 / 10, abs=1e-4)

    @pytest.mark.asyncio
    async def test_all_pending_no_terminal_no_div_zero(self) -> None:
        """All pending → terminal=0, no division by zero, rates=0.0."""
        from app.services.observability.metrics_service import MetricsService

        row = _make_row(
            total=5, succeeded=0, failed=0, timed_out=0,
            cancelled=0, pending=5, running=0,
        )
        db = _mock_db_with_one_row(row)
        result = await MetricsService.get_execution_counts(db, window="15m")

        assert result.success_rate == 0.0
        assert result.failure_rate == 0.0

    @pytest.mark.asyncio
    async def test_window_propagated_in_response(self) -> None:
        """The requested window is echoed in the response."""
        from app.services.observability.metrics_service import MetricsService

        row = _make_row(
            total=0, succeeded=0, failed=0, timed_out=0,
            cancelled=0, pending=0, running=0,
        )
        db = _mock_db_with_one_row(row)
        result = await MetricsService.get_execution_counts(db, window="24h")
        assert result.window == "24h"

    @pytest.mark.asyncio
    async def test_computed_at_is_recent_utc(self) -> None:
        """computed_at is a UTC datetime close to now."""
        from app.services.observability.metrics_service import MetricsService

        row = _make_row(
            total=0, succeeded=0, failed=0, timed_out=0,
            cancelled=0, pending=0, running=0,
        )
        db = _mock_db_with_one_row(row)
        before = datetime.now(UTC)
        result = await MetricsService.get_execution_counts(db)
        after = datetime.now(UTC)
        assert before <= result.computed_at <= after


# ---------------------------------------------------------------------------
# LatencyPercentilesResponse
# ---------------------------------------------------------------------------


class TestGetLatencyPercentiles:
    """Tests for MetricsService.get_latency_percentiles()."""

    @pytest.mark.asyncio
    async def test_no_completed_executions_returns_none_percentiles(self) -> None:
        """No completed executions → sample_count=0, all percentiles None."""
        from app.services.observability.metrics_service import MetricsService

        row = _make_row(
            sample_count=0, p50=None, p95=None, p99=None,
            avg_ms=None, min_ms=None, max_ms=None,
        )
        db = _mock_db_with_one_row(row)
        result = await MetricsService.get_latency_percentiles(db, window="5m")

        assert result.sample_count == 0
        assert result.p50_ms is None
        assert result.p95_ms is None
        assert result.p99_ms is None
        assert result.avg_ms is None

    @pytest.mark.asyncio
    async def test_percentiles_rounded_to_two_decimal_places(self) -> None:
        """Percentile values are rounded to 2 decimal places."""
        from app.services.observability.metrics_service import MetricsService

        row = _make_row(
            sample_count=100,
            p50=123.456789,
            p95=456.789012,
            p99=999.123456,
            avg_ms=200.111111,
            min_ms=50.0,
            max_ms=1000.0,
        )
        db = _mock_db_with_one_row(row)
        result = await MetricsService.get_latency_percentiles(db)

        assert result.sample_count == 100
        assert result.p50_ms == pytest.approx(123.46, abs=0.01)
        assert result.p95_ms == pytest.approx(456.79, abs=0.01)
        assert result.p99_ms == pytest.approx(999.12, abs=0.01)

    @pytest.mark.asyncio
    async def test_window_propagated(self) -> None:
        """Window is echoed in the response."""
        from app.services.observability.metrics_service import MetricsService

        row = _make_row(
            sample_count=0, p50=None, p95=None, p99=None,
            avg_ms=None, min_ms=None, max_ms=None,
        )
        db = _mock_db_with_one_row(row)
        result = await MetricsService.get_latency_percentiles(db, window="1m")
        assert result.window == "1m"


# ---------------------------------------------------------------------------
# ToolMetricsResponse
# ---------------------------------------------------------------------------


class TestGetToolMetrics:
    """Tests for MetricsService.get_tool_metrics()."""

    @pytest.mark.asyncio
    async def test_no_tool_calls_returns_empty_list(self) -> None:
        """No tool calls → empty list, overall_success_rate=0.0."""
        from app.services.observability.metrics_service import MetricsService

        db = _mock_db_with_all_rows([])
        result = await MetricsService.get_tool_metrics(db, window="5m")

        assert result.tools == []
        assert result.total_calls == 0
        assert result.total_successful == 0
        assert result.total_failed == 0
        assert result.overall_success_rate == 0.0

    @pytest.mark.asyncio
    async def test_per_tool_success_rate_computed(self) -> None:
        """Per-tool success_rate = successful / total, overall sums aggregate."""
        from app.services.observability.metrics_service import MetricsService

        rows = [
            _make_row(tool_name="search", total=10, successful=8, failed=2,
                      avg_latency=50.0, p95_latency=100.0),
            _make_row(tool_name="web_browse", total=5, successful=5, failed=0,
                      avg_latency=200.0, p95_latency=400.0),
        ]
        db = _mock_db_with_all_rows(rows)
        result = await MetricsService.get_tool_metrics(db)

        assert result.total_calls == 15
        assert result.total_successful == 13
        assert result.total_failed == 2
        assert result.overall_success_rate == pytest.approx(13 / 15, abs=1e-4)

        search_row = next(t for t in result.tools if t.tool_name == "search")
        assert search_row.success_rate == pytest.approx(0.8, abs=1e-4)
        browse_row = next(t for t in result.tools if t.tool_name == "web_browse")
        assert browse_row.success_rate == 1.0

    @pytest.mark.asyncio
    async def test_null_latency_handled_gracefully(self) -> None:
        """Null avg/p95 latency for a tool does not raise."""
        from app.services.observability.metrics_service import MetricsService

        rows = [
            _make_row(tool_name="fire_forget", total=3, successful=3, failed=0,
                      avg_latency=None, p95_latency=None),
        ]
        db = _mock_db_with_all_rows(rows)
        result = await MetricsService.get_tool_metrics(db)

        assert len(result.tools) == 1
        assert result.tools[0].avg_latency_ms is None
        assert result.tools[0].p95_latency_ms is None

    @pytest.mark.asyncio
    async def test_tool_query_does_not_filter_null_latency(self) -> None:
        """SQL query must NOT exclude rows with latency_ms IS NULL in WHERE."""
        from sqlalchemy.dialects import postgresql

        from app.services.observability.metrics_service import MetricsService

        db = _mock_db_with_all_rows([])
        await MetricsService.get_tool_metrics(db, window="5m")

        stmt = db.execute.call_args[0][0]
        compiled = str(stmt.compile(dialect=postgresql.dialect()))
        assert "latency_ms IS NOT NULL" not in compiled

    @pytest.mark.asyncio
    async def test_successful_tool_call_with_null_latency(self) -> None:
        """Successful tool call with NULL latency is counted in total and successful."""
        from app.services.observability.metrics_service import MetricsService

        rows = [
            _make_row(
                tool_name="async_hook",
                total=1,
                successful=1,
                failed=0,
                avg_latency=None,
                p95_latency=None,
            ),
        ]
        db = _mock_db_with_all_rows(rows)
        result = await MetricsService.get_tool_metrics(db)

        assert result.total_calls == 1
        assert result.total_successful == 1
        assert result.total_failed == 0
        assert result.overall_success_rate == 1.0
        assert result.tools[0].avg_latency_ms is None
        assert result.tools[0].p95_latency_ms is None

    @pytest.mark.asyncio
    async def test_failed_tool_call_with_null_latency(self) -> None:
        """Failed tool call with NULL latency is counted in total and failed."""
        from app.services.observability.metrics_service import MetricsService

        rows = [
            _make_row(
                tool_name="broken_hook",
                total=1,
                successful=0,
                failed=1,
                avg_latency=None,
                p95_latency=None,
            ),
        ]
        db = _mock_db_with_all_rows(rows)
        result = await MetricsService.get_tool_metrics(db)

        assert result.total_calls == 1
        assert result.total_successful == 0
        assert result.total_failed == 1
        assert result.overall_success_rate == 0.0
        assert result.tools[0].avg_latency_ms is None
        assert result.tools[0].p95_latency_ms is None

    @pytest.mark.asyncio
    async def test_mixed_null_and_non_null_latency_counts_all_calls(self) -> None:
        """Mixture of NULL and non-NULL latencies preserves all call counts and latency aggregates."""
        from app.services.observability.metrics_service import MetricsService

        rows = [
            _make_row(
                tool_name="mixed_tool",
                total=4,
                successful=3,
                failed=1,
                avg_latency=150.0,
                p95_latency=195.0,
            ),
        ]
        db = _mock_db_with_all_rows(rows)
        result = await MetricsService.get_tool_metrics(db)

        assert result.total_calls == 4
        assert result.total_successful == 3
        assert result.total_failed == 1
        assert result.overall_success_rate == pytest.approx(0.75, abs=1e-4)
        assert result.tools[0].avg_latency_ms == 150.0
        assert result.tools[0].p95_latency_ms == 195.0


# ---------------------------------------------------------------------------
# TelemetryMetricsResponse
# ---------------------------------------------------------------------------


class TestGetTelemetryMetrics:
    """Tests for MetricsService.get_telemetry_metrics()."""

    @pytest.mark.asyncio
    async def test_empty_db_returns_zero_events(self) -> None:
        """No telemetry events → all counts zero."""
        from app.services.observability.metrics_service import MetricsService

        db = AsyncMock()
        # First execute() call returns empty rows (counts query)
        empty_counts_result = MagicMock()
        empty_counts_result.all.return_value = []
        # Second execute() call returns token sum = 0 (raw SQL query)
        token_result = MagicMock()
        token_result.scalar.return_value = 0
        db.execute.side_effect = [empty_counts_result, token_result]

        result = await MetricsService.get_telemetry_metrics(db, window="5m")

        assert result.total_events == 0
        assert result.events_per_minute == 0.0
        assert result.events_by_type == {}
        assert result.events_by_severity == {}
        assert result.error_event_count == 0
        assert result.total_tokens_consumed == 0

    @pytest.mark.asyncio
    async def test_redis_stats_injected_into_response(self) -> None:
        """redis_stream_length and redis_pending_messages are passed through."""
        from app.services.observability.metrics_service import MetricsService

        db = AsyncMock()
        empty_counts_result = MagicMock()
        empty_counts_result.all.return_value = []
        token_result = MagicMock()
        token_result.scalar.return_value = 0
        db.execute.side_effect = [empty_counts_result, token_result]

        result = await MetricsService.get_telemetry_metrics(
            db, window="5m",
            redis_stream_length=42,
            redis_pending_messages=7,
        )

        assert result.redis_stream_length == 42
        assert result.redis_pending_messages == 7

    @pytest.mark.asyncio
    async def test_error_severity_counted_separately(self) -> None:
        """Events with severity 'error' or 'critical' appear in error_event_count."""
        from app.services.observability.metrics_service import MetricsService

        db = AsyncMock()
        count_rows = [
            _make_row(event_type="step_completed", severity="info", cnt=10),
            _make_row(event_type="tool_call", severity="error", cnt=3),
            _make_row(event_type="system", severity="critical", cnt=1),
        ]
        counts_result = MagicMock()
        counts_result.all.return_value = count_rows
        token_result = MagicMock()
        token_result.scalar.return_value = 0
        db.execute.side_effect = [counts_result, token_result]

        result = await MetricsService.get_telemetry_metrics(db, window="15m")

        assert result.total_events == 14
        assert result.error_event_count == 4  # 3 error + 1 critical
        assert result.events_by_severity["error"] == 3
        assert result.events_by_severity["critical"] == 1

    @pytest.mark.asyncio
    async def test_events_per_minute_computed_for_5m_window(self) -> None:
        """events_per_minute = total / window_seconds * 60."""
        from app.services.observability.metrics_service import MetricsService

        db = AsyncMock()
        count_rows = [
            _make_row(event_type="step_completed", severity="info", cnt=300),
        ]
        counts_result = MagicMock()
        counts_result.all.return_value = count_rows
        token_result = MagicMock()
        token_result.scalar.return_value = 0
        db.execute.side_effect = [counts_result, token_result]

        result = await MetricsService.get_telemetry_metrics(db, window="5m")
        # 300 events / 300 seconds * 60 = 60 events/min
        assert result.events_per_minute == pytest.approx(60.0, abs=0.01)

    @pytest.mark.asyncio
    async def test_token_query_uses_regex_guard_for_malformed_values(self) -> None:
        """Token SQL query guards integer cast with regex so malformed values do not crash."""
        from app.services.observability.metrics_service import MetricsService

        db = AsyncMock()
        counts_result = MagicMock()
        counts_result.all.return_value = []
        token_result = MagicMock()
        token_result.scalar.return_value = 420
        db.execute.side_effect = [counts_result, token_result]

        result = await MetricsService.get_telemetry_metrics(db, window="5m")

        assert result.total_tokens_consumed == 420
        token_sql = str(db.execute.call_args_list[1][0][0])
        assert "^[0-9]+$" in token_sql
        assert "CASE" in token_sql

    @pytest.mark.asyncio
    async def test_token_count_none_scalar_defaults_to_zero(self) -> None:
        """If token query returns None scalar, total_tokens_consumed defaults to 0."""
        from app.services.observability.metrics_service import MetricsService

        db = AsyncMock()
        counts_result = MagicMock()
        counts_result.all.return_value = []
        token_result = MagicMock()
        token_result.scalar.return_value = None
        db.execute.side_effect = [counts_result, token_result]

        result = await MetricsService.get_telemetry_metrics(db, window="5m")
        assert result.total_tokens_consumed == 0


# ---------------------------------------------------------------------------
# TelemetryEventCreate token_count validation
# ---------------------------------------------------------------------------


class TestTelemetryTokenValidation:
    """Tests for TelemetryEventCreate payload.total_tokens validation."""

    def test_valid_integer_total_tokens_accepted(self) -> None:
        import uuid

        from app.schemas.telemetry_schemas import TelemetryEventCreate

        ev = TelemetryEventCreate(
            execution_id=uuid.uuid4(),
            event_type="token_count",
            payload={"total_tokens": 250},
        )
        assert ev.payload["total_tokens"] == 250

    def test_zero_total_tokens_accepted(self) -> None:
        import uuid

        from app.schemas.telemetry_schemas import TelemetryEventCreate

        ev = TelemetryEventCreate(
            execution_id=uuid.uuid4(),
            event_type="token_count",
            payload={"total_tokens": 0},
        )
        assert ev.payload["total_tokens"] == 0

    def test_missing_or_none_total_tokens_accepted(self) -> None:
        import uuid

        from app.schemas.telemetry_schemas import TelemetryEventCreate

        ev_missing = TelemetryEventCreate(
            execution_id=uuid.uuid4(),
            event_type="token_count",
            payload={},
        )
        ev_none = TelemetryEventCreate(
            execution_id=uuid.uuid4(),
            event_type="token_count",
            payload={"total_tokens": None},
        )
        assert ev_missing.payload == {}
        assert ev_none.payload["total_tokens"] is None

    @pytest.mark.parametrize("bad_value", ["abc", "", True, -1, 12.5])
    def test_malformed_total_tokens_rejected(self, bad_value: object) -> None:
        import uuid

        from pydantic import ValidationError

        from app.schemas.telemetry_schemas import TelemetryEventCreate

        with pytest.raises(ValidationError, match="total_tokens"):
            TelemetryEventCreate(
                execution_id=uuid.uuid4(),
                event_type="token_count",
                payload={"total_tokens": bad_value},
            )


# ---------------------------------------------------------------------------
# TIME_WINDOW_SECONDS dict values
# ---------------------------------------------------------------------------


class TestTimeWindowConstants:
    """Sanity-checks on the TIME_WINDOW_SECONDS dict."""

    def test_all_expected_windows_present(self) -> None:
        from app.schemas.observability_schemas import TIME_WINDOW_SECONDS

        assert set(TIME_WINDOW_SECONDS.keys()) == {"1m", "5m", "15m", "1h", "24h"}

    def test_values_are_monotonically_increasing(self) -> None:
        from app.schemas.observability_schemas import TIME_WINDOW_SECONDS

        ordered = ["1m", "5m", "15m", "1h", "24h"]
        values = [TIME_WINDOW_SECONDS[k] for k in ordered]
        assert values == sorted(values)

    def test_specific_values(self) -> None:
        from app.schemas.observability_schemas import TIME_WINDOW_SECONDS

        assert TIME_WINDOW_SECONDS["1m"] == 60
        assert TIME_WINDOW_SECONDS["5m"] == 300
        assert TIME_WINDOW_SECONDS["15m"] == 900
        assert TIME_WINDOW_SECONDS["1h"] == 3600
        assert TIME_WINDOW_SECONDS["24h"] == 86400

