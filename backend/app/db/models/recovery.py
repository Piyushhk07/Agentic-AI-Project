"""Recovery action model definition.

Complies with DATABASE_SCHEMA.md Section 3.8.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class RecoveryAction(Base):
    """Audit-logged self-healing and recovery actions attempted on an execution."""

    __tablename__ = "recovery_actions"

    __table_args__ = (
        CheckConstraint(
            "strategy_type IN ('retry', 'retry_with_backoff', 'fallback_model', 'reduce_context', "
            "'skip_step', 'human_escalation', 'circuit_break', 'checkpoint_resume')",
            name="recovery_actions_strategy_check",
        ),
        CheckConstraint(
            "status IN ('pending', 'awaiting_approval', 'running', 'succeeded', 'failed', 'cancelled')",
            name="recovery_actions_status_check",
        ),
        CheckConstraint(
            "completed_at IS NULL OR completed_at >= started_at",
            name="recovery_actions_completion_logic",
        ),
        Index("idx_recovery_actions_exec_status", "execution_id", "status"),
    )

    action_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    execution_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("executions.execution_id", ondelete="CASCADE", name="fk_recovery_actions_execution_id"),
        nullable=False,
    )
    strategy_type: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(String(50), nullable=False, default="pending")
    preconditions: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    outcome: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    approved_by: Mapped[str | None] = mapped_column(String(255), nullable=True)

    execution: Mapped[Execution] = relationship("Execution", back_populates="recovery_actions")  # noqa: F821

