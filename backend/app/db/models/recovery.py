"""Recovery action model definition (extended for Task 1.6.2).

Stores sandboxed, approval-bound recovery execution attempts linked to
RecoveryProposal with idempotency, verification, and rollback tracking.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class RecoveryAction(Base):
    """Audit-logged sandboxed recovery actions linked to approved proposals."""

    __tablename__ = "recovery_actions"

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'awaiting_approval', 'queued', 'running', 'succeeded', "
            "'failed', 'timed_out', 'partially_succeeded', 'cancelled', 'skipped', "
            "'rolled_back', 'rollback_failed', 'requires_manual_intervention')",
            name="recovery_actions_status_check",
        ),
        CheckConstraint(
            "completed_at IS NULL OR completed_at >= started_at",
            name="recovery_actions_completion_logic",
        ),
        Index("idx_recovery_actions_exec_status", "execution_id", "status"),
        Index("idx_recovery_actions_proposal", "proposal_id"),
        Index(
            "uq_recovery_actions_idempotency_key",
            "idempotency_key",
            unique=True,
            postgresql_where="idempotency_key IS NOT NULL",
        ),
        Index(
            "uq_recovery_actions_active_proposal",
            "proposal_id",
            unique=True,
            postgresql_where=(
                "proposal_id IS NOT NULL AND is_dry_run = false "
                "AND status IN ('pending', 'awaiting_approval', 'queued', 'running')"
            ),
        ),
    )

    action_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    execution_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "executions.execution_id",
            ondelete="CASCADE",
            name="fk_recovery_actions_execution_id",
        ),
        nullable=False,
    )
    proposal_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "recovery_proposals.proposal_id",
            ondelete="CASCADE",
            name="fk_recovery_actions_proposal_id",
        ),
        nullable=True,
    )
    proposal_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    approved_content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    strategy_type: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(String(50), nullable=False, default="pending")
    preconditions: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    outcome: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    verification_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    verification_details: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    rollback_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    rollback_details: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    prior_state: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    is_dry_run: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    approval_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "recovery_approvals.approval_id",
            ondelete="SET NULL",
            name="fk_recovery_actions_approval_id",
        ),
        nullable=True,
    )
    pre_state_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    post_state_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    reconciliation_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    reconciliation_details: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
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
