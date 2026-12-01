"""Execution, ExecutionStep, and ToolCall models.

Complies with DATABASE_SCHEMA.md Section 3.2, 3.3, 3.4.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class Execution(Base):
    """Central fact table representing single execution runs of an agent."""

    __tablename__ = "executions"

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'running', 'succeeded', 'failed', 'cancelled', 'timeout')",
            name="executions_status_check",
        ),
        CheckConstraint(
            "completed_at IS NULL OR completed_at >= started_at",
            name="executions_completion_logic",
        ),
    )

    execution_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    agent_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("agents.agent_id", ondelete="RESTRICT", name="fk_executions_agent_id"),
        nullable=False,
        index=True,
    )
    task_id: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default="pending",
        index=True,
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    outcome: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    # Relationships
    agent: Mapped[Agent] = relationship("Agent", back_populates="executions")  # noqa: F821
    steps: Mapped[list[ExecutionStep]] = relationship(
        "ExecutionStep",
        back_populates="execution",
        cascade="all, delete-orphan",
        order_by="ExecutionStep.step_number",
    )
    tool_calls: Mapped[list[ToolCall]] = relationship(
        "ToolCall",
        back_populates="execution",
        cascade="all, delete-orphan",
    )
    predictions: Mapped[list[FailurePrediction]] = relationship(  # noqa: F821
        "FailurePrediction",
        back_populates="execution",
        cascade="all, delete-orphan",
    )
    rca_report: Mapped[RcaReport | None] = relationship(  # noqa: F821
        "RcaReport",
        back_populates="execution",
        uselist=False,
        cascade="all, delete-orphan",
    )
    recovery_actions: Mapped[list[RecoveryAction]] = relationship(  # noqa: F821
        "RecoveryAction",
        back_populates="execution",
        cascade="all, delete-orphan",
    )


class ExecutionStep(Base):
    """Ordered log of logical execution phases."""

    __tablename__ = "execution_steps"

    __table_args__ = (
        UniqueConstraint("execution_id", "step_number", name="execution_steps_unique_step"),
        CheckConstraint(
            "step_type IN ('plan', 'retrieve', 'generate', 'validate', 'tool_call', 'aggregate', 'reflect', 'finalize')",
            name="execution_steps_type_check",
        ),
        CheckConstraint("latency_ms >= 0", name="execution_steps_latency_check"),
    )

    step_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    execution_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("executions.execution_id", ondelete="CASCADE", name="fk_execution_steps_execution_id"),
        nullable=False,
        index=True,
    )
    step_number: Mapped[int] = mapped_column(Integer, nullable=False)
    step_type: Mapped[str] = mapped_column(String(100), nullable=False)
    input: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    output: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    execution: Mapped[Execution] = relationship("Execution", back_populates="steps")
    tool_calls: Mapped[list[ToolCall]] = relationship(
        "ToolCall",
        back_populates="step",
    )


class ToolCall(Base):
    """Atomic record of external tool invocations."""

    __tablename__ = "tool_calls"

    __table_args__ = (
        CheckConstraint(
            "success = TRUE OR error_message IS NOT NULL",
            name="tool_calls_success_error_check",
        ),
        CheckConstraint("latency_ms >= 0", name="tool_calls_latency_check"),
    )

    tool_call_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    execution_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("executions.execution_id", ondelete="CASCADE", name="fk_tool_calls_execution_id"),
        nullable=False,
        index=True,
    )
    step_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("execution_steps.step_id", ondelete="SET NULL", name="fk_tool_calls_step_id"),
        nullable=True,
    )
    tool_name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    arguments: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    response: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    success: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    called_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    execution: Mapped[Execution] = relationship("Execution", back_populates="tool_calls")
    step: Mapped[ExecutionStep | None] = relationship("ExecutionStep", back_populates="tool_calls")

