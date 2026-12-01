"""Extend recovery_actions and audit_log for controlled recovery execution (Task 1.6.2).

Revision ID: 006_extend_recovery_actions
Revises: 005_add_recovery_proposals
Create Date: 2026-12-02 00:02:00.000000+00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "006_extend_recovery_actions"
down_revision: str | None = "005_add_recovery_proposals"
branch_labels: str | tuple[str, ...] | None = None
depends_on: str | tuple[str, ...] | None = None


def upgrade() -> None:
    """Add proposal binding, idempotency, verification, and rollback columns."""
    op.drop_constraint("recovery_actions_strategy_check", "recovery_actions", type_="check")
    op.drop_constraint("recovery_actions_status_check", "recovery_actions", type_="check")
    op.drop_constraint("audit_log_action_check", "audit_log", type_="check")

    op.create_check_constraint(
        "audit_log_action_check",
        "audit_log",
        "action IN ('create', 'update', 'delete', 'approve', 'reject', "
        "'activate', 'deactivate', 'cancel', 'expire', 'supersede', 'invalid_approval', "
        "'dry_run', 'queue', 'execute', 'verify', 'rollback', 'kill_switch', 'retry', 'timeout')",
    )

    op.add_column("recovery_actions", sa.Column("proposal_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.add_column("recovery_actions", sa.Column("proposal_version", sa.Integer(), nullable=True))
    op.add_column("recovery_actions", sa.Column("approved_content_hash", sa.String(length=64), nullable=True))
    op.add_column("recovery_actions", sa.Column("idempotency_key", sa.String(length=128), nullable=True))
    op.add_column("recovery_actions", sa.Column("attempt_number", sa.Integer(), server_default="1", nullable=False))
    op.add_column("recovery_actions", sa.Column("max_attempts", sa.Integer(), server_default="3", nullable=False))
    op.add_column("recovery_actions", sa.Column("verification_status", sa.String(length=32), nullable=True))
    op.add_column(
        "recovery_actions",
        sa.Column(
            "verification_details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    op.add_column("recovery_actions", sa.Column("rollback_status", sa.String(length=32), nullable=True))
    op.add_column(
        "recovery_actions",
        sa.Column(
            "rollback_details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    op.add_column(
        "recovery_actions",
        sa.Column(
            "prior_state",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    op.add_column("recovery_actions", sa.Column("is_dry_run", sa.Boolean(), server_default="false", nullable=False))

    op.create_foreign_key(
        "fk_recovery_actions_proposal_id",
        "recovery_actions",
        "recovery_proposals",
        ["proposal_id"],
        ["proposal_id"],
        ondelete="CASCADE",
    )
    op.create_check_constraint(
        "recovery_actions_status_check",
        "recovery_actions",
        "status IN ('pending', 'awaiting_approval', 'queued', 'running', 'succeeded', "
        "'failed', 'timed_out', 'partially_succeeded', 'cancelled', 'skipped', "
        "'rolled_back', 'rollback_failed', 'requires_manual_intervention')",
    )
    op.create_index("idx_recovery_actions_proposal", "recovery_actions", ["proposal_id"])
    op.create_index(
        "uq_recovery_actions_idempotency_key",
        "recovery_actions",
        ["idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )
    op.create_index(
        "uq_recovery_actions_active_proposal",
        "recovery_actions",
        ["proposal_id"],
        unique=True,
        postgresql_where=sa.text(
            "proposal_id IS NOT NULL AND is_dry_run = false "
            "AND status IN ('pending', 'awaiting_approval', 'queued', 'running')"
        ),
    )


def downgrade() -> None:
    """Revert Task 1.6.2 recovery_actions extensions."""
    op.drop_index("uq_recovery_actions_active_proposal", table_name="recovery_actions")
    op.drop_index("uq_recovery_actions_idempotency_key", table_name="recovery_actions")
    op.drop_index("idx_recovery_actions_proposal", table_name="recovery_actions")
    op.drop_constraint("recovery_actions_status_check", "recovery_actions", type_="check")
    op.drop_constraint("fk_recovery_actions_proposal_id", "recovery_actions", type_="foreignkey")

    for col in (
        "is_dry_run",
        "prior_state",
        "rollback_details",
        "rollback_status",
        "verification_details",
        "verification_status",
        "max_attempts",
        "attempt_number",
        "idempotency_key",
        "approved_content_hash",
        "proposal_version",
        "proposal_id",
    ):
        op.drop_column("recovery_actions", col)

    op.create_check_constraint(
        "recovery_actions_strategy_check",
        "recovery_actions",
        "strategy_type IN ('retry', 'retry_with_backoff', 'fallback_model', 'reduce_context', "
        "'skip_step', 'human_escalation', 'circuit_break', 'checkpoint_resume')",
    )
    op.create_check_constraint(
        "recovery_actions_status_check",
        "recovery_actions",
        "status IN ('pending', 'awaiting_approval', 'running', 'succeeded', 'failed', 'cancelled')",
    )
    op.drop_constraint("audit_log_action_check", "audit_log", type_="check")
    op.create_check_constraint(
        "audit_log_action_check",
        "audit_log",
        "action IN ('create', 'update', 'delete', 'approve', 'reject', "
        "'activate', 'deactivate', 'cancel', 'expire', 'supersede', 'invalid_approval')",
    )

