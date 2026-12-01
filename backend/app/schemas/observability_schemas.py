"""Observability, metrics, and health check response schemas.

Covers execution metrics, latency distributions, tool analytics, telemetry
pipeline health, infrastructure component health, and aggregated platform overview.
Complies with AGENTS.md Section 3.5 (Pydantic v2 ConfigDict) and Section 6 (Naming).
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.rca_schemas import RcaOverviewResponse
from app.schemas.shadow_prediction_schemas import ShadowPredictionOverviewResponse

# ---------------------------------------------------------------------------
# Shared types
# ---------------------------------------------------------------------------

HealthStatus = Literal["HEALTHY", "DEGRADED", "UNHEALTHY", "UNKNOWN"]
TimeWindow = Literal["1m", "5m", "15m", "1h", "24h"]

TIME_WINDOW_SECONDS: dict[str, int] = {
    "1m": 60,
    "5m": 300,
    "15m": 900,
    "1h": 3600,
    "24h": 86400,
}


# ---------------------------------------------------------------------------
# Execution metrics schemas
# ---------------------------------------------------------------------------


class ExecutionCountsResponse(BaseModel):
    """Counts of executions grouped by terminal status within a time window."""

    model_config = ConfigDict(frozen=True)

    window: TimeWindow = Field(..., description="Requested aggregation window")
    total: int = Field(..., description="Total executions started in the window")
    succeeded: int = Field(..., description="Executions that completed successfully")
    failed: int = Field(..., description="Executions that ended in failure")
    timed_out: int = Field(..., description="Executions that exceeded their deadline")
    cancelled: int = Field(..., description="Executions cancelled by the caller")
    pending: int = Field(..., description="Executions still in pending state")
    running: int = Field(..., description="Executions still running")
    success_rate: float = Field(..., ge=0.0, le=1.0, description="Fraction of terminal executions that succeeded")
    failure_rate: float = Field(..., ge=0.0, le=1.0, description="Fraction of terminal executions that failed or timed out")
    computed_at: datetime = Field(..., description="UTC timestamp when these metrics were computed")


class LatencyPercentilesResponse(BaseModel):
    """Execution duration latency distribution within a time window."""

    model_config = ConfigDict(frozen=True)

    window: TimeWindow
    sample_count: int = Field(..., description="Number of completed executions included in the sample")
    p50_ms: float | None = Field(None, description="Median latency in milliseconds")
    p95_ms: float | None = Field(None, description="95th percentile latency in milliseconds")
    p99_ms: float | None = Field(None, description="99th percentile latency in milliseconds")
    avg_ms: float | None = Field(None, description="Mean latency in milliseconds")
    min_ms: float | None = Field(None, description="Minimum observed latency in milliseconds")
    max_ms: float | None = Field(None, description="Maximum observed latency in milliseconds")
    computed_at: datetime


# ---------------------------------------------------------------------------
# Tool metrics schemas
# ---------------------------------------------------------------------------


class ToolMetricRow(BaseModel):
    """Per-tool aggregate statistics."""

    model_config = ConfigDict(frozen=True)

    tool_name: str
    total_calls: int
    successful_calls: int
    failed_calls: int
    success_rate: float = Field(..., ge=0.0, le=1.0)
    avg_latency_ms: float | None = None
    p95_latency_ms: float | None = None


class ToolMetricsResponse(BaseModel):
    """Aggregated per-tool call statistics within a time window."""

    model_config = ConfigDict(frozen=True)

    window: TimeWindow
    tools: list[ToolMetricRow] = Field(default_factory=list)
    total_calls: int
    total_successful: int
    total_failed: int
    overall_success_rate: float = Field(..., ge=0.0, le=1.0)
    computed_at: datetime


# ---------------------------------------------------------------------------
# Telemetry / ingestion metrics schemas
# ---------------------------------------------------------------------------


class TelemetryMetricsResponse(BaseModel):
    """Telemetry pipeline ingestion and event-type distribution statistics."""

    model_config = ConfigDict(frozen=True)

    window: TimeWindow
    total_events: int = Field(..., description="Total events recorded in the window")
    events_per_minute: float = Field(..., description="Average event ingestion rate per minute")
    events_by_type: dict[str, int] = Field(default_factory=dict, description="Counts per event_type")
    events_by_severity: dict[str, int] = Field(default_factory=dict, description="Counts per severity level")
    error_event_count: int = Field(..., description="Count of events with severity='error' or 'critical'")
    total_tokens_consumed: int = Field(..., description="Sum of total_tokens across token_count events")
    redis_stream_length: int = Field(..., description="Current Redis stream backlog length")
    redis_pending_messages: int = Field(..., description="Unacknowledged messages in consumer group PEL")
    computed_at: datetime


# ---------------------------------------------------------------------------
# Infrastructure health schemas
# ---------------------------------------------------------------------------


class ComponentHealthResponse(BaseModel):
    """Health report for a single infrastructure component."""

    model_config = ConfigDict(frozen=True)

    name: str
    status: HealthStatus
    response_time_ms: float | None = Field(None, description="Connectivity probe round-trip in milliseconds")
    detail: str | None = Field(None, description="Human-readable status detail or error summary")
    checked_at: datetime


class InfrastructureHealthResponse(BaseModel):
    """Aggregate infrastructure health, composed of per-component checks."""

    model_config = ConfigDict(frozen=True)

    overall_status: HealthStatus
    components: list[ComponentHealthResponse]
    checked_at: datetime


# ---------------------------------------------------------------------------
# Platform overview schema
# ---------------------------------------------------------------------------


class PlatformOverviewResponse(BaseModel):
    """High-level platform health and activity summary for the dashboard."""

    model_config = ConfigDict(frozen=True)

    platform_status: HealthStatus
    executions: ExecutionCountsResponse
    latency: LatencyPercentilesResponse
    telemetry: TelemetryMetricsResponse
    infrastructure: InfrastructureHealthResponse
    shadow_prediction: ShadowPredictionOverviewResponse | None = Field(
        default=None,
        description="Read-only shadow-mode in-flight failure prediction summary",
    )
    rca: RcaOverviewResponse | None = Field(
        default=None,
        description="Read-only Root Cause Analysis pipeline summary",
    )
    uptime_seconds: float | None = Field(None, description="Process uptime in seconds")
    computed_at: datetime

