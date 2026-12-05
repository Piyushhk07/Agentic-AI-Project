"""Add agent_credentials, agent_event_receipts, and extend audit_log constraints.

Revision ID: 011_agent_credentials_dedup
Revises: 010_audit_log_auth_actions
Create Date: 2026-12-05 20:15:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "011_agent_credentials_dedup"
down_revision: str | None = "010_audit_log_auth_actions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create agent_credentials and agent_event_receipts tables and extend audit_log."""
    op.create_table(
        "agent_credentials",
        sa.Column("credential_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "agent_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("agents.agent_id", ondelete="CASCADE", name="fk_agent_credentials_agent_id"),
            nullable=False,
        ),
        sa.Column("key_prefix", sa.String(length=24), nullable=False),
        sa.Column("key_hash", sa.String(length=128), nullable=False),
        sa.Column("label", sa.String(length=100), nullable=False, server_default="default"),
        sa.Column(
            "scopes",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[\"agent:events:write\"]'::jsonb"),
        ),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column(
            "created_by_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.user_id", ondelete="SET NULL", name="fk_agent_credentials_user_id"),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("idx_agent_credentials_agent_id", "agent_credentials", ["agent_id"])
    op.create_index(
        "idx_agent_credentials_key_hash", "agent_credentials", ["key_hash"], unique=True
    )

    op.create_table(
        "agent_event_receipts",
        sa.Column("event_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "agent_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "agents.agent_id",
                ondelete="CASCADE",
                name="fk_agent_event_receipts_agent_id",
            ),
            nullable=False,
        ),
        sa.Column("execution_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "idx_agent_event_receipts_execution_id", "agent_event_receipts", ["execution_id"]
    )
    op.create_index("idx_agent_event_receipts_agent_id", "agent_event_receipts", ["agent_id"])

    op.execute(
        "ALTER TABLE audit_log DROP CONSTRAINT IF EXISTS ck_audit_log_audit_log_action_check"
    )
    op.execute(
        "ALTER TABLE audit_log DROP CONSTRAINT IF EXISTS ck_audit_log_audit_log_entity_check"
    )
    op.create_check_constraint(
        "audit_log_action_check",
        "audit_log",
        "action IN ('create', 'update', 'delete', 'approve', 'reject', "
        "'activate', 'deactivate', 'cancel', 'expire', 'supersede', 'invalid_approval', "
        "'dry_run', 'queue', 'execute', 'verify', 'rollback', 'kill_switch', 'retry', "
        "'timeout', 'reconcile', 'login_success', 'login_failure', 'logout', "
        "'refresh_rotated', 'refresh_reuse_detected', 'user_created', 'role_changed', "
        "'account_status_changed', 'authorization_denied', "
        "'agent_registered', 'agent_credential_created', 'agent_credential_rotated', "
        "'agent_credential_revoked', 'agent_credential_rejected')",
    )
    op.create_check_constraint(
        "audit_log_entity_check",
        "audit_log",
        "entity_type IN ('agent', 'agent_credential', 'execution', 'recovery_action', "
        "'recovery_proposal', 'model_version', 'rca_report', 'auth_user', 'authorization')",
    )


def downgrade() -> None:
    """Drop agent_event_receipts, agent_credentials, and restore audit_log constraints."""
    op.execute(
        "ALTER TABLE audit_log DROP CONSTRAINT IF EXISTS ck_audit_log_audit_log_action_check"
    )
    op.execute(
        "ALTER TABLE audit_log DROP CONSTRAINT IF EXISTS ck_audit_log_audit_log_entity_check"
    )
    op.create_check_constraint(
        "audit_log_action_check",
        "audit_log",
        "action IN ('create', 'update', 'delete', 'approve', 'reject', "
        "'activate', 'deactivate', 'cancel', 'expire', 'supersede', 'invalid_approval', "
        "'dry_run', 'queue', 'execute', 'verify', 'rollback', 'kill_switch', 'retry', "
        "'timeout', 'reconcile', 'login_success', 'login_failure', 'logout', "
        "'refresh_rotated', 'refresh_reuse_detected', 'user_created', 'role_changed', "
        "'account_status_changed', 'authorization_denied')",
    )
    op.create_check_constraint(
        "audit_log_entity_check",
        "audit_log",
        "entity_type IN ('agent', 'execution', 'recovery_action', 'recovery_proposal', "
        "'model_version', 'rca_report', 'auth_user', 'authorization')",
    )

    op.drop_index("idx_agent_event_receipts_agent_id", table_name="agent_event_receipts")
    op.drop_index("idx_agent_event_receipts_execution_id", table_name="agent_event_receipts")
    op.drop_table("agent_event_receipts")

    op.drop_index("idx_agent_credentials_key_hash", table_name="agent_credentials")
    op.drop_index("idx_agent_credentials_agent_id", table_name="agent_credentials")
    op.drop_table("agent_credentials")
