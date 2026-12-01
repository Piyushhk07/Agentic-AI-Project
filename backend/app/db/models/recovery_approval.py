"""Immutable recovery approval record model for exact version binding (Task 1.6.2.1)."""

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
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class RecoveryApproval(Base):
    """Immutable human approval record bound to exact proposal version & content hash."""

    __tablename__ = "recovery_approvals"

    __table_args__ = (
        CheckConstraint(
            "approval_type IN ('execution', 'rollback')",
            name="recovery_approvals_type_check",
        ),
        Index("idx_recovery_approvals_proposal", "proposal_id", "proposal_version"),
        Index(
            "uq_recovery_approvals_exec",
            "proposal_id",
            "proposal_version",
            unique=True,
            postgresql_where="approval_type = 'execution' AND is_valid = true",
        ),
        Index(
            "uq_recovery_approvals_rollback",
            "target_action_id",
            unique=True,
            postgresql_where="approval_type = 'rollback' AND is_valid = true",
        ),
    )

    approval_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    proposal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "recovery_proposals.proposal_id",
            ondelete="CASCADE",
            name="fk_recovery_approvals_proposal_id",
        ),
        nullable=False,
    )
    proposal_version: Mapped[int] = mapped_column(Integer, nullable=False)
    approved_content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    approval_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default="execution"
    )
    target_action_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "recovery_actions.action_id",
            ondelete="CASCADE",
            name="fk_recovery_approvals_target_action_id",
        ),
        nullable=True,
    )
    reviewer_id: Mapped[str] = mapped_column(String(255), nullable=False)
    decision_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_valid: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    invalidated_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    approved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

