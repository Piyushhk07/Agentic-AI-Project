"""Agent request and response Pydantic schemas.

Complies with AGENTS.md Section 3.5 and API_DESIGN.md Section 3.1.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class AgentConfigSchema(BaseModel):
    """Configuration parameters for an AI agent."""

    model_config = ConfigDict(str_strip_whitespace=True, frozen=False)

    model: str = Field(
        default="qwen2.5:1.5b-instruct-q4_K_M",
        description="LLM model identifier",
    )
    tool_timeout_ms: int = Field(
        default=30000,
        ge=1000,
        le=300000,
        description="Per-tool call timeout in milliseconds",
    )
    max_steps: int = Field(default=50, ge=1, le=500, description="Maximum execution step ceiling")
    checkpoint_interval_steps: int = Field(
        default=5, ge=1, description="Interval in steps between persistent checkpoints"
    )
    tools: list[str] = Field(default_factory=list, description="List of registered tools available to agent")
    fallback_models: list[str] = Field(
        default_factory=lambda: ["qwen2.5:3b-instruct-q4_K_M", "gemini-flash"],
        description="Fallback models ordered by preference",
    )
    recovery_budget_tokens: int = Field(
        default=10000, ge=500, description="Token allowance reserved for recovery operations"
    )


class AgentCreateRequest(BaseModel):
    """Schema for registering a new agent."""

    model_config = ConfigDict(str_strip_whitespace=True, frozen=False)

    name: str = Field(..., min_length=1, max_length=255, description="Unique human-readable agent name")
    type: Literal["langgraph", "react", "custom", "openai_functions", "crewai"] = Field(
        ..., description="Agent framework type"
    )
    config: AgentConfigSchema = Field(default_factory=AgentConfigSchema, description="Agent runtime configuration")


class AgentUpdateRequest(BaseModel):
    """Schema for updating an existing agent."""

    model_config = ConfigDict(str_strip_whitespace=True, frozen=False)

    name: str | None = Field(default=None, min_length=1, max_length=255)
    config: dict[str, Any] | None = Field(default=None)


class AgentResponse(BaseModel):
    """Public representation of an agent."""

    model_config = ConfigDict(from_attributes=True)

    agent_id: uuid.UUID
    name: str
    type: str
    config: dict[str, Any]
    created_at: datetime
    updated_at: datetime


class AgentCredentialCreateRequest(BaseModel):
    """Request schema for issuing a new agent ingestion credential."""

    model_config = ConfigDict(str_strip_whitespace=True, frozen=False)

    label: str = Field(
        default="default",
        min_length=1,
        max_length=100,
        description="Human-readable label identifying this credential",
    )


class AgentCredentialSummaryResponse(BaseModel):
    """Non-sensitive summary of an issued agent credential."""

    model_config = ConfigDict(from_attributes=True)

    credential_id: uuid.UUID
    agent_id: uuid.UUID
    key_prefix: str
    label: str
    scopes: list[str]
    is_active: bool
    created_at: datetime
    last_used_at: datetime | None = None
    revoked_at: datetime | None = None


class AgentCredentialIssuedResponse(BaseModel):
    """Response returned once upon credential creation or rotation (includes raw key)."""

    credential: AgentCredentialSummaryResponse
    api_key: str = Field(
        ...,
        description="Plaintext agent API key returned once; store securely",
    )


AgentEventTypeLiteral = Literal[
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


class AgentEventIngestItem(BaseModel):
    """Canonical framework-neutral agent event accepted by POST /api/v1/agent-events."""

    model_config = ConfigDict(str_strip_whitespace=True, frozen=False)

    event_id: uuid.UUID = Field(..., description="Stable client-generated UUID for idempotency")
    event_type: AgentEventTypeLiteral = Field(..., description="Canonical event type")
    schema_version: Literal["1.0.0"] = Field(
        default="1.0.0",
        description="Event contract version",
    )
    execution_id: uuid.UUID = Field(..., description="Execution correlation UUID")
    agent_id: uuid.UUID | None = Field(
        default=None,
        description="Optional agent UUID (must match authenticated credential if provided)",
    )
    trace_id: str = Field(..., min_length=1, max_length=128, description="Trace correlation ID")
    span_id: str = Field(..., min_length=1, max_length=128, description="Span identifier")
    parent_span_id: str | None = Field(default=None, max_length=128)
    timestamp: datetime = Field(..., description="UTC ISO-8601 timestamp")
    sequence_number: int = Field(..., ge=0, description="Monotonic sequence number per execution")
    step_id: uuid.UUID | None = Field(default=None, description="Step UUID if scoped to a step")
    tool_name: str | None = Field(default=None, max_length=255, description="Tool name if applicable")
    duration_ms: int | None = Field(default=None, ge=0, description="Duration in milliseconds")
    status: str | None = Field(default=None, max_length=64, description="Lifecycle status")
    error_type: str | None = Field(default=None, max_length=128)
    error_message: str | None = Field(default=None, max_length=2000)
    metadata: dict[str, Any] = Field(default_factory=dict)


class AgentEventBatchIngestRequest(BaseModel):
    """Batch request envelope for POST /api/v1/agent-events."""

    model_config = ConfigDict(str_strip_whitespace=True, frozen=False)

    schema_version: Literal["1.0.0"] = Field(default="1.0.0")
    events: list[AgentEventIngestItem] = Field(..., min_length=1, max_length=100)


class AgentEventBatchIngestResponse(BaseModel):
    """Ingestion acknowledgement summary."""

    accepted: int
    duplicates: int
    shadow_checkpoints_enqueued: int
    execution_ids: list[uuid.UUID]


