"""Add simulator_states, recovery_approvals, and reconciliation columns (Task 1.6.2.1).

Revision ID: 007_persistent_simulator_and_approvals
Revises: 006_extend_recovery_actions
Create Date: 2026-12-02 00:12:00.000000+00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "007_persistent_sim_approvals"
down_revision: str | None = "006_extend_recovery_actions"
branch_labels: str | tuple[str, ...] | None = None
depends_on: str | tuple[str, ...] | None = None


def upgrade() -> None:
    """Create simulator_states and recovery_approvals; extend recovery_actions & audit_log."""
    op.drop_constraint("audit_log_action_check", "audit_log", type_="check")
    op.create_check_constraint(
        "audit_log_action_check",
        "audit_log",
        "action IN ('create', 'update', 'delete', 'approve', 'reject', "
        "'activate', 'deactivate', 'cancel', 'expire', 'supersede', 'invalid_approval', "
        "'dry_run', 'queue', 'execute', 'verify', 'rollback', 'kill_switch', 'retry', "
        "'timeout', 'reconcile')",
    )

    op.create_table(
        "simulator_states",
        sa.Column("execution_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("state_version", sa.Integer(), server_default="1", nullable=False),
        sa.Column(
            "tool_timeouts_ms",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "cooldowns",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "fallback_selections",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "suspended_tools",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "manual_investigations",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "retry_outcomes",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["execution_id"],
            ["executions.execution_id"],
            name="fk_simulator_states_execution_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("execution_id", name=op.f("pk_simulator_states")),
    )

    op.create_table(
        "recovery_approvals",
        sa.Column("approval_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("proposal_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("proposal_version", sa.Integer(), nullable=False),
        sa.Column("approved_content_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "approval_type",
            sa.String(length=32),
            server_default="execution",
            nullable=False,
        ),
        sa.Column("target_action_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("reviewer_id", sa.String(length=255), nullable=False),
        sa.Column("decision_reason", sa.Text(), nullable=True),
        sa.Column("is_valid", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("invalidated_reason", sa.Text(), nullable=True),
        sa.Column(
            "approved_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "approval_type IN ('execution', 'rollback')",
            name="recovery_approvals_type_check",
        ),
        sa.ForeignKeyConstraint(
            ["proposal_id"],
            ["recovery_proposals.proposal_id"],
            name="fk_recovery_approvals_proposal_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["target_action_id"],
            ["recovery_actions.action_id"],
            name="fk_recovery_approvals_target_action_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("approval_id", name=op.f("pk_recovery_approvals")),
    )
    op.create_index(
        "idx_recovery_approvals_proposal",
        "recovery_approvals",
        ["proposal_id", "proposal_version"],
    )
    op.create_index(
        "uq_recovery_approvals_exec",
        "recovery_approvals",
        ["proposal_id", "proposal_version"],
        unique=True,
        postgresql_where=sa.text("approval_type = 'execution' AND is_valid = true"),
    )
    op.create_index(
        "uq_recovery_approvals_rollback",
        "recovery_approvals",
        ["target_action_id"],
        unique=True,
        postgresql_where=sa.text("approval_type = 'rollback' AND is_valid = true"),
    )

    op.add_column("recovery_actions", sa.Column("approval_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.add_column("recovery_actions", sa.Column("pre_state_version", sa.Integer(), nullable=True))
    op.add_column("recovery_actions", sa.Column("post_state_version", sa.Integer(), nullable=True))
    op.add_column(
        "recovery_actions",
        sa.Column("cancel_requested", sa.Boolean(), server_default="false", nullable=False),
    )
    op.add_column("recovery_actions", sa.Column("reconciliation_status", sa.String(length=32), nullable=True))
    op.add_column(
        "recovery_actions",
        sa.Column(
            "reconciliation_details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    op.create_foreign_key(
        "fk_recovery_actions_approval_id",
        "recovery_actions",
        "recovery_approvals",
        ["approval_id"],
        ["approval_id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    """Revert Task 1.6.2.1 tables and columns."""
    op.drop_constraint("fk_recovery_actions_approval_id", "recovery_actions", type_="foreignkey")
    for col in (
        "reconciliation_details",
        "reconciliation_status",
        "cancel_requested",
        "post_state_version",
        "pre_state_version",
        "approval_id",
    ):
        op.drop_column("recovery_actions", col)

    op.drop_index("uq_recovery_approvals_rollback", table_name="recovery_approvals")
    op.drop_index("uq_recovery_approvals_exec", table_name="recovery_approvals")
    op.drop_index("idx_recovery_approvals_proposal", table_name="recovery_approvals")
    op.drop_table("recovery_approvals")
    op.drop_table("simulator_states")

    op.drop_constraint("audit_log_action_check", "audit_log", type_="check")
    op.create_check_constraint(
        "audit_log_action_check",
        "audit_log",
        "action IN ('create', 'update', 'delete', 'approve', 'reject', "
        "'activate', 'deactivate', 'cancel', 'expire', 'supersede', 'invalid_approval', "
        "'dry_run', 'queue', 'execute', 'verify', 'rollback', 'kill_switch', 'retry', 'timeout')",
    )
