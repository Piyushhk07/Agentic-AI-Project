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

