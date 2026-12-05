"""Audit log model for immutable tracking of all state-changing events.

Complies with DATABASE_SCHEMA.md Section 3.10 and AGENTS.md Architecture Rule #6.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Index, String, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class AuditLog(Base):
    """Immutable audit trail for compliance, forensic analysis, and recovery tracking."""

    __tablename__ = "audit_log"

    __table_args__ = (
        CheckConstraint(
            "action IN ('create', 'update', 'delete', 'approve', 'reject', "
            "'activate', 'deactivate', 'cancel', 'expire', 'supersede', 'invalid_approval', "
            "'dry_run', 'queue', 'execute', 'verify', 'rollback', 'kill_switch', 'retry', "
            "'timeout', 'reconcile', 'login_success', 'login_failure', 'logout', "
            "'refresh_rotated', 'refresh_reuse_detected', 'user_created', 'role_changed', "
            "'account_status_changed', 'authorization_denied', "
            "'agent_registered', 'agent_credential_created', 'agent_credential_rotated', "
            "'agent_credential_revoked', 'agent_credential_rejected')",
            name="audit_log_action_check",
        ),
        CheckConstraint(
            "entity_type IN ('agent', 'agent_credential', 'execution', 'recovery_action', "
            "'recovery_proposal', 'model_version', 'rca_report', 'auth_user', 'authorization')",
            name="audit_log_entity_check",
        ),
        Index("idx_audit_log_entity", "entity_type", "entity_id", "created_at"),
    )

    log_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    entity_type: Mapped[str] = mapped_column(String(100), nullable=False)
    entity_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    action: Mapped[str] = mapped_column(String(50), nullable=False)
    actor: Mapped[str] = mapped_column(String(255), nullable=False)
    details: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
