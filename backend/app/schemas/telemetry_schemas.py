"""Telemetry ingestion, query, and pipeline status schemas."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

TelemetryEventType = Literal[
    "token_count",
    "latency_spike",
    "context_window_warning",
    "model_timeout",
    "tool_retry",
    "rate_limit_hit",
    "memory_snapshot",
    "step_start",
    "step_end",
    "execution_start",
    "execution_end",
    "error_raised",
    "recovery_triggered",
]

TelemetrySeverityType = Literal["debug", "info", "warning", "error", "critical"]


class TelemetryEventCreate(BaseModel):
    """Schema for incoming telemetry event payloads."""

    model_config = ConfigDict(str_strip_whitespace=True, frozen=False)

    event_id: uuid.UUID | None = Field(default=None, description="Optional client UUID; generated if null")
    execution_id: uuid.UUID = Field(..., description="Target execution UUID")
    event_type: TelemetryEventType = Field(..., description="Categorical event taxonomy")
    payload: dict[str, Any] = Field(default_factory=dict, description="Event-specific metadata")
    severity: TelemetrySeverityType = Field(default="info", description="Log / alert severity")
    created_at: datetime | None = Field(default=None, description="Event timestamp (defaults to server time)")

    @model_validator(mode="after")
    def validate_token_count_payload(self) -> TelemetryEventCreate:
        """Validate total_tokens when provided on token_count events."""
        if self.event_type == "token_count" and "total_tokens" in self.payload:
            total_tokens = self.payload["total_tokens"]
            if total_tokens is not None and (
                isinstance(total_tokens, bool)
                or not isinstance(total_tokens, int)
                or total_tokens < 0
            ):
                raise ValueError("payload.total_tokens must be a non-negative integer")
        return self


class TelemetryEventResponse(BaseModel):
    """Response schema for telemetry event."""

    model_config = ConfigDict(from_attributes=True)

    event_id: uuid.UUID
    execution_id: uuid.UUID
    event_type: str
    payload: dict[str, Any]
    severity: str
    created_at: datetime


class PipelineStatusResponse(BaseModel):
    """Real-time diagnostic health and queue statistics for the telemetry pipeline."""

    model_config = ConfigDict(frozen=True)

    redis_connected: bool
    stream_key: str
    stream_length: int
    consumer_group: str
    consumer_group_exists: bool
    pending_messages_count: int
    consumers_count: int
    database_connected: bool
    total_telemetry_events_count: int
