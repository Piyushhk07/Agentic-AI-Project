"""Real-Time Metrics Service.

Computes aggregated execution, latency, tool call, and telemetry metrics from
PostgreSQL using indexed, time-windowed queries. Reuses the existing database
session and ORM models without introducing new tables or heavyweight pipelines.

Complies with AGENTS.md Architecture Rule #1 (no business logic in routes),
Rule #2 (no direct DB in routes), Rule #3 (no cross-service imports), and
Section 3.4 (async throughout).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import case, cast, func, select, text
from sqlalchemy.dialects.postgresql import DOUBLE_PRECISION
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.execution import Execution, ToolCall
from app.db.models.telemetry import TelemetryEvent
from app.schemas.observability_schemas import (
    TIME_WINDOW_SECONDS,
    ExecutionCountsResponse,
    LatencyPercentilesResponse,
    TelemetryMetricsResponse,
    TimeWindow,
    ToolMetricRow,
    ToolMetricsResponse,
)

logger = logging.getLogger(__name__)


def _window_start(window: TimeWindow) -> datetime:
    """Return the UTC start timestamp for the given time window identifier."""
    seconds = TIME_WINDOW_SECONDS[window]
    return datetime.now(UTC) - timedelta(seconds=seconds)


class MetricsService:
    """Service computing platform observability metrics from indexed PostgreSQL queries."""

    # ------------------------------------------------------------------
    # Execution counts & rates
    # ------------------------------------------------------------------

    @staticmethod
    async def get_execution_counts(
        db: AsyncSession,
        window: TimeWindow = "5m",
    ) -> ExecutionCountsResponse:
        """Return execution status distribution and derived success/failure rates.

        Args:
            db: Async database session.
            window: Aggregation time window identifier.

        Returns:
            ExecutionCountsResponse with counts and computed rates.
        """
        since = _window_start(window)

        # Single aggregate query across all statuses — avoids N round-trips
        stmt = (
            select(
                func.count().label("total"),
                func.sum(case((Execution.status == "succeeded", 1), else_=0)).label("succeeded"),
                func.sum(case((Execution.status == "failed", 1), else_=0)).label("failed"),
                func.sum(case((Execution.status == "timeout", 1), else_=0)).label("timed_out"),
                func.sum(case((Execution.status == "cancelled", 1), else_=0)).label("cancelled"),
                func.sum(case((Execution.status == "pending", 1), else_=0)).label("pending"),
                func.sum(case((Execution.status == "running", 1), else_=0)).label("running"),
            )
            .where(Execution.started_at >= since)
        )

        result = await db.execute(stmt)
        row = result.one()

        total = int(row.total or 0)
        succeeded = int(row.succeeded or 0)
        failed = int(row.failed or 0)
        timed_out = int(row.timed_out or 0)
        cancelled = int(row.cancelled or 0)
        pending = int(row.pending or 0)
        running = int(row.running or 0)

        terminal = succeeded + failed + timed_out + cancelled
        success_rate = succeeded / terminal if terminal > 0 else 0.0
        failure_rate = (failed + timed_out) / terminal if terminal > 0 else 0.0

        return ExecutionCountsResponse(
            window=window,
            total=total,
            succeeded=succeeded,
            failed=failed,
            timed_out=timed_out,
            cancelled=cancelled,
            pending=pending,
            running=running,
            success_rate=round(success_rate, 4),
            failure_rate=round(failure_rate, 4),
            computed_at=datetime.now(UTC),
        )

    # ------------------------------------------------------------------
    # Latency percentiles
    # ------------------------------------------------------------------

    @staticmethod
    async def get_latency_percentiles(
        db: AsyncSession,
        window: TimeWindow = "5m",
    ) -> LatencyPercentilesResponse:
        """Compute execution duration latency percentiles using PostgreSQL's percentile_cont.

        Args:
            db: Async database session.
            window: Aggregation time window identifier.

        Returns:
            LatencyPercentilesResponse with p50/p95/p99/avg/min/max in milliseconds.
        """
        since = _window_start(window)

        # Only completed executions have both started_at and completed_at
        stmt = (
            select(
                func.count().label("sample_count"),
                func.percentile_cont(0.5).within_group(
                    cast(func.extract("epoch", Execution.completed_at - Execution.started_at), DOUBLE_PRECISION) * 1000
                ).label("p50"),
                func.percentile_cont(0.95).within_group(
                    cast(func.extract("epoch", Execution.completed_at - Execution.started_at), DOUBLE_PRECISION) * 1000
                ).label("p95"),
                func.percentile_cont(0.99).within_group(
                    cast(func.extract("epoch", Execution.completed_at - Execution.started_at), DOUBLE_PRECISION) * 1000
                ).label("p99"),
                func.avg(
                    cast(func.extract("epoch", Execution.completed_at - Execution.started_at), DOUBLE_PRECISION) * 1000
                ).label("avg_ms"),
                func.min(
                    cast(func.extract("epoch", Execution.completed_at - Execution.started_at), DOUBLE_PRECISION) * 1000
                ).label("min_ms"),
                func.max(
                    cast(func.extract("epoch", Execution.completed_at - Execution.started_at), DOUBLE_PRECISION) * 1000
                ).label("max_ms"),
            )
            .where(
                Execution.started_at >= since,
                Execution.completed_at.is_not(None),
            )
        )

        result = await db.execute(stmt)
        row = result.one()

        def _float_or_none(v: Any) -> float | None:
            return round(float(v), 2) if v is not None else None

        return LatencyPercentilesResponse(
            window=window,
            sample_count=int(row.sample_count or 0),
            p50_ms=_float_or_none(row.p50),
            p95_ms=_float_or_none(row.p95),
            p99_ms=_float_or_none(row.p99),
            avg_ms=_float_or_none(row.avg_ms),
            min_ms=_float_or_none(row.min_ms),
            max_ms=_float_or_none(row.max_ms),
            computed_at=datetime.now(UTC),
        )

    # ------------------------------------------------------------------
    # Tool call metrics
    # ------------------------------------------------------------------

    @staticmethod
    async def get_tool_metrics(
        db: AsyncSession,
        window: TimeWindow = "5m",
    ) -> ToolMetricsResponse:
        """Aggregate per-tool call success rates and latency within a time window.

        Args:
            db: Async database session.
            window: Aggregation time window identifier.

        Returns:
            ToolMetricsResponse with per-tool and overall statistics.
        """
        since = _window_start(window)

        stmt = (
            select(
                ToolCall.tool_name,
                func.count().label("total"),
                func.sum(case((ToolCall.success.is_(True), 1), else_=0)).label("successful"),
                func.sum(case((ToolCall.success.is_(False), 1), else_=0)).label("failed"),
                func.avg(cast(ToolCall.latency_ms, DOUBLE_PRECISION)).label("avg_latency"),
                func.percentile_cont(0.95).within_group(
                    cast(ToolCall.latency_ms, DOUBLE_PRECISION)
                ).label("p95_latency"),
            )
            .where(ToolCall.called_at >= since)
            .group_by(ToolCall.tool_name)
            .order_by(func.count().desc())
            .limit(50)
        )

        result = await db.execute(stmt)
        rows = result.all()

        tools: list[ToolMetricRow] = []
        overall_total = overall_successful = overall_failed = 0

        for row in rows:
            total = int(row.total or 0)
            successful = int(row.successful or 0)
            failed = int(row.failed or 0)
            overall_total += total
            overall_successful += successful
            overall_failed += failed
            tools.append(
                ToolMetricRow(
                    tool_name=row.tool_name,
                    total_calls=total,
                    successful_calls=successful,
                    failed_calls=failed,
                    success_rate=round(successful / total, 4) if total > 0 else 0.0,
                    avg_latency_ms=round(float(row.avg_latency), 2) if row.avg_latency is not None else None,
                    p95_latency_ms=round(float(row.p95_latency), 2) if row.p95_latency is not None else None,
                )
            )

        overall_success_rate = round(overall_successful / overall_total, 4) if overall_total > 0 else 0.0

        return ToolMetricsResponse(
            window=window,
            tools=tools,
            total_calls=overall_total,
            total_successful=overall_successful,
            total_failed=overall_failed,
            overall_success_rate=overall_success_rate,
            computed_at=datetime.now(UTC),
        )

    # ------------------------------------------------------------------
    # Telemetry ingestion metrics
    # ------------------------------------------------------------------

    @staticmethod
    async def get_telemetry_metrics(
        db: AsyncSession,
        window: TimeWindow = "5m",
        redis_stream_length: int = 0,
        redis_pending_messages: int = 0,
    ) -> TelemetryMetricsResponse:
        """Aggregate telemetry event statistics for the ingestion pipeline.

        Args:
            db: Async database session.
            window: Aggregation time window identifier.
            redis_stream_length: Current Redis stream backlog (injected from StreamConsumer).
            redis_pending_messages: Current PEL size (injected from StreamConsumer).

        Returns:
            TelemetryMetricsResponse with event counts, rates, and token totals.
        """
        since = _window_start(window)
        window_seconds = TIME_WINDOW_SECONDS[window]

        # Count by event_type and severity in one query
        counts_stmt = (
            select(
                TelemetryEvent.event_type,
                TelemetryEvent.severity,
                func.count().label("cnt"),
            )
            .where(TelemetryEvent.created_at >= since)
            .group_by(TelemetryEvent.event_type, TelemetryEvent.severity)
        )
        counts_result = await db.execute(counts_stmt)
        count_rows = counts_result.all()

        events_by_type: dict[str, int] = {}
        events_by_severity: dict[str, int] = {}
        total_events = 0
        error_event_count = 0

        for row in count_rows:
            cnt = int(row.cnt or 0)
            total_events += cnt
            events_by_type[row.event_type] = events_by_type.get(row.event_type, 0) + cnt
            events_by_severity[row.severity] = events_by_severity.get(row.severity, 0) + cnt
            if row.severity in ("error", "critical"):
                error_event_count += cnt

        # Sum token_count events' total_tokens from JSONB payload using a regex guard
        # so missing, empty, or malformed non-integer values safely evaluate to 0
        # instead of raising a PostgreSQL integer-cast error.
        token_raw = await db.execute(
            text(
                "SELECT COALESCE("
                "  SUM("
                "    CASE "
                "      WHEN (payload->>'total_tokens') ~ '^[0-9]+$' "
                "      THEN (payload->>'total_tokens')::bigint "
                "      ELSE 0 "
                "    END"
                "  ), "
                "  0"
                ") AS total_tokens "
                "FROM telemetry_events "
                "WHERE created_at >= :since AND event_type = 'token_count'"
            ),
            {"since": since},
        )
        total_tokens = int(token_raw.scalar() or 0)

        events_per_minute = round((total_events / window_seconds) * 60, 2) if window_seconds > 0 else 0.0

        return TelemetryMetricsResponse(
            window=window,
            total_events=total_events,
            events_per_minute=events_per_minute,
            events_by_type=events_by_type,
            events_by_severity=events_by_severity,
            error_event_count=error_event_count,
            total_tokens_consumed=total_tokens,
            redis_stream_length=redis_stream_length,
            redis_pending_messages=redis_pending_messages,
            computed_at=datetime.now(UTC),
        )

