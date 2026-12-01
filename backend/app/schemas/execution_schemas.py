"""Execution request and response schemas.

Complies with AGENTS.md Section 3.5 and API_DESIGN.md Section 3.2.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ExecutionCreateRequest(BaseModel):
    """Payload to initiate or track an agent execution."""

    model_config = ConfigDict(str_strip_whitespace=True, frozen=False)

    agent_id: uuid.UUID = Field(..., description="UUID of the agent to execute")
    task_id: str = Field(..., min_length=1, max_length=255, description="External task identifier")
    task_description: str = Field(..., min_length=1, max_length=2000, description="Task prompt / instructions")
    config_override: dict[str, Any] | None = Field(default=None, description="Optional per-run config overrides")


class ExecutionStepResponse(BaseModel):
    """Schema representing an execution step record."""

    model_config = ConfigDict(from_attributes=True)

    step_id: uuid.UUID
    execution_id: uuid.UUID
    step_number: int
    step_type: str
    input: dict[str, Any] | None = None
    output: dict[str, Any] | None = None
    latency_ms: int | None = None
    started_at: datetime


class ToolCallResponse(BaseModel):
    """Schema representing an atomic tool invocation."""

    model_config = ConfigDict(from_attributes=True)

    tool_call_id: uuid.UUID
    execution_id: uuid.UUID
    step_id: uuid.UUID | None = None
    tool_name: str
    arguments: dict[str, Any] | None = None
    response: dict[str, Any] | None = None
    latency_ms: int | None = None
    success: bool
    error_message: str | None = None
    called_at: datetime


class ExecutionResponse(BaseModel):
    """Public representation of an execution."""

    model_config = ConfigDict(from_attributes=True)

    execution_id: uuid.UUID
    agent_id: uuid.UUID
    task_id: str
    status: Literal["pending", "running", "succeeded", "failed", "cancelled", "timeout"]
    started_at: datetime
    completed_at: datetime | None = None
    error_message: str | None = None
    outcome: dict[str, Any] | None = None


class ExecutionDetailResponse(ExecutionResponse):
    """Detailed execution representation with steps and tool calls."""

    steps: list[ExecutionStepResponse] = Field(default_factory=list)
    tool_calls: list[ToolCallResponse] = Field(default_factory=list)


# Simulation Request & Response Schemas
SimulationScenarioType = Literal[
    "success",
    "tool_timeout",
    "api_failure",
    "rate_limit",
    "high_latency",
    "repeated_tool_failures",
    "partial_failure",
]


class SimulateExecutionRequest(BaseModel):
    """Request to trigger a synthetic agent execution simulation."""

    model_config = ConfigDict(str_strip_whitespace=True, frozen=False)

    scenario: SimulationScenarioType = Field(
        default="success",
        description="Failure scenario or execution profile to simulate",
    )
    agent_id: uuid.UUID | None = Field(
        default=None,
        description="Optional agent ID; if not provided, a default simulator agent is used",
    )
    task_id: str | None = Field(
        default=None,
        description="Optional task identifier; auto-generated if omitted",
    )
    task_description: str | None = Field(
        default=None,
        description="Optional description of the task being simulated",
    )
    seed: int | None = Field(
        default=None,
        description="Deterministic random seed for reproducible simulation traces",
    )
    publish_to_stream: bool = Field(
        default=True,
        description="Whether to publish generated telemetry events to Redis Streams",
    )
    persist_to_db: bool = Field(
        default=True,
        description="Whether to persist execution, steps, and tool calls directly to PostgreSQL",
    )


class SimulateBatchRequest(BaseModel):
    """Request to trigger a batch of synthetic agent executions."""

    model_config = ConfigDict(str_strip_whitespace=True, frozen=False)

    count: int = Field(default=5, ge=1, le=100, description="Number of executions to simulate")
    scenarios: list[SimulationScenarioType] | None = Field(
        default=None,
        description="Optional list of scenarios to sample from; defaults to balanced mix",
    )
    agent_id: uuid.UUID | None = Field(
        default=None,
        description="Optional agent ID for all simulated executions in batch",
    )
    seed: int | None = Field(
        default=None,
        description="Base random seed for reproducible batch generation",
    )
    publish_to_stream: bool = Field(default=True)
    persist_to_db: bool = Field(default=True)


class SimulateExecutionResponse(BaseModel):
    """Summary of a simulated agent execution."""

    model_config = ConfigDict(from_attributes=True)

    execution_id: uuid.UUID
    agent_id: uuid.UUID
    task_id: str
    scenario: str
    status: str
    step_count: int
    tool_call_count: int
    telemetry_event_count: int
    duration_ms: int
    tokens_used: int
    error_message: str | None = None
    stream_message_ids: list[str] = Field(default_factory=list)
