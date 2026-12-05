"""Framework-neutral standardized event contract (schema_version 1.0.0)."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from agent_observability.redaction import redact_dict, redact_string

EVENT_SCHEMA_VERSION = "1.0.0"

AgentEventType = Literal[
    "execution.started",
    "execution.completed",
    "execution.failed",
    "step.started",
    "step.completed",
    "step.failed",
    "tool.started",
    "tool.completed",
    "tool.failed",
    "llm.requested",
    "llm.completed",
    "llm.failed",
    "retry.started",
    "retry.completed",
]

EVENT_TYPES: tuple[str, ...] = (
    "execution.started",
    "execution.completed",
    "execution.failed",
    "step.started",
    "step.completed",
    "step.failed",
    "tool.started",
    "tool.completed",
    "tool.failed",
    "llm.requested",
    "llm.completed",
    "llm.failed",
    "retry.started",
    "retry.completed",
)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class AgentEvent(BaseModel):
    """Canonical framework-neutral event emitted by instrumented AI agents."""

    model_config = ConfigDict(str_strip_whitespace=True, frozen=True)

    event_id: uuid.UUID = Field(default_factory=uuid.uuid4)
    event_type: AgentEventType
    schema_version: str = Field(default=EVENT_SCHEMA_VERSION, min_length=1, max_length=32)
    execution_id: uuid.UUID
    agent_id: uuid.UUID | None = None
    trace_id: str = Field(..., min_length=1, max_length=128)
    span_id: str = Field(..., min_length=1, max_length=128)
    parent_span_id: str | None = Field(default=None, max_length=128)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    sequence_number: int = Field(..., ge=0)
    step_id: uuid.UUID | None = None
    tool_name: str | None = Field(default=None, max_length=255)
    duration_ms: int | None = Field(default=None, ge=0)
    status: str | None = Field(default=None, max_length=64)
    error_type: str | None = Field(default=None, max_length=128)
    error_message: str | None = Field(default=None, max_length=2000)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("timestamp", mode="before")
    @classmethod
    def _normalize_timestamp(cls, value: Any) -> datetime:
        if isinstance(value, str):
            parsed = datetime.fromisoformat(value)
            return _ensure_utc(parsed)
        if isinstance(value, datetime):
            return _ensure_utc(value)
        raise ValueError("timestamp must be a datetime or ISO-8601 string")

    @field_validator("error_message", mode="before")
    @classmethod
    def _redact_error_message(cls, value: Any) -> str | None:
        if value is None:
            return None
        return redact_string(str(value), max_length=1500)

    @field_validator("metadata", mode="before")
    @classmethod
    def _redact_metadata(cls, value: Any) -> dict[str, Any]:
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise ValueError("metadata must be a mapping")
        return redact_dict(value)

    def to_canonical_json(self) -> str:
        """Serialize the event deterministically for transport or hashing."""
        payload = self.model_dump(mode="json")
        return json.dumps(payload, sort_keys=True, separators=(",", ":"))


class AgentEventBatch(BaseModel):
    """Batch envelope accepted by POST /api/v1/agent-events."""

    model_config = ConfigDict(str_strip_whitespace=True, frozen=True)

    schema_version: str = Field(default=EVENT_SCHEMA_VERSION, min_length=1, max_length=32)
    events: list[AgentEvent] = Field(..., min_length=1, max_length=100)

    def to_canonical_json(self) -> str:
        """Serialize the batch deterministically."""
        return json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))

