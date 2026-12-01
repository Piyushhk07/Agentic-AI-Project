"""Observability, metrics, and infrastructure health API endpoints.

Provides real-time platform visibility into execution activity, latency
distributions, tool call health, telemetry pipeline state, and infrastructure
component connectivity.

All business logic is in app.services.observability. Route handlers are thin
wrappers complying with AGENTS.md Architecture Rule #1 and Rule #2.
"""

from __future__ import annotations

import time

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_database_session, get_stream_consumer
from app.schemas.observability_schemas import (
    ExecutionCountsResponse,
    InfrastructureHealthResponse,
    LatencyPercentilesResponse,
    PlatformOverviewResponse,
    TelemetryMetricsResponse,
    TimeWindow,
    ToolMetricsResponse,
)
from app.services.observability.health_service import HealthService
from app.services.observability.metrics_service import MetricsService
from app.services.prediction.shadow_prediction_service import ShadowPredictionService
from app.services.rca.rca_service import RcaService
from app.services.telemetry.stream_consumer import StreamConsumer

router = APIRouter(prefix="/observability", tags=["Observability"])

# Track application start time for uptime reporting
_APP_START_TIME: float = time.monotonic()


@router.get(
    "/overview",
    response_model=PlatformOverviewResponse,
    summary="Platform health and activity summary",
)
async def get_platform_overview(
    window: TimeWindow = Query(default="5m", description="Time window for metrics aggregation"),
    db: AsyncSession | None = Depends(get_database_session),
    consumer: StreamConsumer = Depends(get_stream_consumer),
) -> PlatformOverviewResponse:
    """Return a high-level snapshot of platform health, executions, latency, and telemetry."""
    from datetime import UTC, datetime

    # Gather Redis stream stats for telemetry metrics
    pipeline_status = await consumer.get_pipeline_status(db=None)

    executions, latency, infrastructure = await _gather_base_metrics(db, window)

    telemetry = await MetricsService.get_telemetry_metrics(
        db=db,
        window=window,
        redis_stream_length=pipeline_status.stream_length,
        redis_pending_messages=pipeline_status.pending_messages_count,
    ) if db is not None else _empty_telemetry(window)

    platform_status = infrastructure.overall_status
    uptime = round(time.monotonic() - _APP_START_TIME, 1)

    shadow_overview = await ShadowPredictionService.get_overview(db=db)
    rca_overview = await RcaService.get_overview(db=db)

    return PlatformOverviewResponse(
        platform_status=platform_status,
        executions=executions,
        latency=latency,
        telemetry=telemetry,
        infrastructure=infrastructure,
        shadow_prediction=shadow_overview,
        rca=rca_overview,
        uptime_seconds=uptime,
        computed_at=datetime.now(UTC),
    )


@router.get(
    "/executions",
    response_model=ExecutionCountsResponse,
    summary="Execution counts and success/failure rates",
)
async def get_execution_metrics(
    window: TimeWindow = Query(default="5m"),
    db: AsyncSession | None = Depends(get_database_session),
) -> ExecutionCountsResponse:
    """Return execution status distribution and computed success/failure rates."""
    if db is None:
        return _empty_execution_counts(window)
    return await MetricsService.get_execution_counts(db, window)


@router.get(
    "/latency",
    response_model=LatencyPercentilesResponse,
    summary="Execution latency percentile distribution",
)
async def get_latency_metrics(
    window: TimeWindow = Query(default="5m"),
    db: AsyncSession | None = Depends(get_database_session),
) -> LatencyPercentilesResponse:
    """Return p50/p95/p99 and avg/min/max execution duration in milliseconds."""
    if db is None:
        return _empty_latency(window)
    return await MetricsService.get_latency_percentiles(db, window)


@router.get(
    "/tools",
    response_model=ToolMetricsResponse,
    summary="Per-tool call success rates and latency",
)
async def get_tool_metrics(
    window: TimeWindow = Query(default="5m"),
    db: AsyncSession | None = Depends(get_database_session),
) -> ToolMetricsResponse:
    """Return per-tool call counts, success rates, and latency aggregates."""
    if db is None:
        return _empty_tool_metrics(window)
    return await MetricsService.get_tool_metrics(db, window)


@router.get(
    "/telemetry",
    response_model=TelemetryMetricsResponse,
    summary="Telemetry pipeline ingestion statistics",
)
async def get_telemetry_metrics(
    window: TimeWindow = Query(default="5m"),
    db: AsyncSession | None = Depends(get_database_session),
    consumer: StreamConsumer = Depends(get_stream_consumer),
) -> TelemetryMetricsResponse:
    """Return event counts, ingestion rate, error distribution, and Redis queue depth."""
    pipeline_status = await consumer.get_pipeline_status(db=None)

    if db is None:
        return _empty_telemetry(window)

    return await MetricsService.get_telemetry_metrics(
        db=db,
        window=window,
        redis_stream_length=pipeline_status.stream_length,
        redis_pending_messages=pipeline_status.pending_messages_count,
    )


@router.get(
    "/infrastructure",
    response_model=InfrastructureHealthResponse,
    summary="Infrastructure component connectivity health",
)
async def get_infrastructure_health(
    db: AsyncSession | None = Depends(get_database_session),
) -> InfrastructureHealthResponse:
    """Run live probes against PostgreSQL, Redis, and Redis Streams consumer group."""
    return await HealthService.get_infrastructure_health(db)


@router.get(
    "/health",
    response_model=InfrastructureHealthResponse,
    summary="Alias for /infrastructure — returns overall platform health",
)
async def get_observability_health(
    db: AsyncSession | None = Depends(get_database_session),
) -> InfrastructureHealthResponse:
    """Convenience alias for infrastructure health check."""
    return await HealthService.get_infrastructure_health(db)


# ---------------------------------------------------------------------------
# Private helpers — empty/degraded responses when DB is unavailable
# ---------------------------------------------------------------------------

def _empty_execution_counts(window: TimeWindow) -> ExecutionCountsResponse:
    from datetime import UTC, datetime
    return ExecutionCountsResponse(
        window=window,
        total=0, succeeded=0, failed=0, timed_out=0, cancelled=0, pending=0, running=0,
        success_rate=0.0, failure_rate=0.0,
        computed_at=datetime.now(UTC),
    )


def _empty_latency(window: TimeWindow) -> LatencyPercentilesResponse:
    from datetime import UTC, datetime
    return LatencyPercentilesResponse(
        window=window, sample_count=0,
        p50_ms=None, p95_ms=None, p99_ms=None,
        avg_ms=None, min_ms=None, max_ms=None,
        computed_at=datetime.now(UTC),
    )


def _empty_tool_metrics(window: TimeWindow) -> ToolMetricsResponse:
    from datetime import UTC, datetime
    return ToolMetricsResponse(
        window=window, tools=[],
        total_calls=0, total_successful=0, total_failed=0,
        overall_success_rate=0.0,
        computed_at=datetime.now(UTC),
    )


def _empty_telemetry(window: TimeWindow) -> TelemetryMetricsResponse:
    from datetime import UTC, datetime
    return TelemetryMetricsResponse(
        window=window, total_events=0, events_per_minute=0.0,
        events_by_type={}, events_by_severity={},
        error_event_count=0, total_tokens_consumed=0,
        redis_stream_length=0, redis_pending_messages=0,
        computed_at=datetime.now(UTC),
    )


async def _gather_base_metrics(
    db: AsyncSession | None,
    window: TimeWindow,
) -> tuple[ExecutionCountsResponse, LatencyPercentilesResponse, InfrastructureHealthResponse]:
    """Gather execution counts, latency, and infrastructure health.

    DB metrics queries are run sequentially on the shared session (SQLAlchemy async
    sessions do not support concurrent operations on the same session object).
    Infrastructure health probes open their own short-lived connections and are
    therefore safe to run independently after the DB queries complete.
    """
    if db is None:
        infra = await HealthService.get_infrastructure_health(db)
        return _empty_execution_counts(window), _empty_latency(window), infra

    # Run DB-bound queries sequentially — same session cannot be used concurrently
    executions = await MetricsService.get_execution_counts(db, window)
    latency = await MetricsService.get_latency_percentiles(db, window)
    # Health probes open their own connections; pass db only for the postgres ping
    infra = await HealthService.get_infrastructure_health(db)
    return executions, latency, infra

