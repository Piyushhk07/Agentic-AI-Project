"""Recovery proposal ORM model for human-approved remediation planning (Task 1.6.1).

Stores structured recovery proposals, server-computed risk assessments, and
human approval decisions separately from executed RecoveryAction records.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class RecoveryProposal(Base):
    """Human-approved recovery proposal generated from an eligible RCA report."""

    __tablename__ = "recovery_proposals"

    __table_args__ = (
        CheckConstraint(
            "risk_score >= 0.0 AND risk_score <= 1.0",
            name="recovery_proposals_risk_score_check",
        ),
        CheckConstraint(
            "risk_level IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL')",
            name="recovery_proposals_risk_level_check",
        ),
        CheckConstraint(
            "proposal_status IN ('proposed', 'pending_approval', 'approved', "
            "'rejected', 'cancelled', 'expired', 'superseded', 'blocked')",
            name="recovery_proposals_status_check",
        ),
        Index("idx_recovery_proposals_exec_status", "execution_id", "proposal_status"),
        Index("idx_recovery_proposals_rca", "rca_report_id"),
        Index("idx_recovery_proposals_risk_status", "risk_level", "proposal_status"),
        Index(
            "uq_recovery_proposals_active_rca",
            "rca_report_id",
            unique=True,
            postgresql_where="proposal_status IN ('proposed', 'pending_approval')",
        ),
    )

    proposal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    execution_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "executions.execution_id",
            ondelete="CASCADE",
            name="fk_recovery_proposals_execution_id",
        ),
        nullable=False,
    )
    rca_report_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "rca_reports.report_id",
            ondelete="CASCADE",
            name="fk_recovery_proposals_rca_report_id",
        ),
        nullable=False,
    )
    proposal_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    strategy_id: Mapped[str] = mapped_column(String(100), nullable=False)
    failure_category: Mapped[str] = mapped_column(String(100), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    supporting_evidence_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    preconditions: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    expected_benefit: Mapped[str] = mapped_column(Text, nullable=False)
    potential_risks: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    risk_score: Mapped[float] = mapped_column(Float, nullable=False)
    risk_level: Mapped[str] = mapped_column(String(16), nullable=False)
    approval_requirement: Mapped[str] = mapped_column(String(64), nullable=False)
    risk_breakdown: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    proposal_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="pending_approval"
    )
    reviewer_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.user_id", ondelete="SET NULL", name="fk_recovery_proposals_created_by"),
        nullable=True,
    )
    decision_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    superseded_by_proposal_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "recovery_proposals.proposal_id",
            ondelete="SET NULL",
            name="fk_recovery_proposals_superseded_by",
        ),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
