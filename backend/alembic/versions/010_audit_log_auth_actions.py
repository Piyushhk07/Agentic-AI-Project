"""Extend audit_log check constraints for auth and RBAC events.

Revision ID: 010_audit_log_auth_actions
Revises: 009_users_and_refresh_sessions
Create Date: 2026-12-02 02:12:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "010_audit_log_auth_actions"
down_revision: str | None = "009_users_and_refresh_sessions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Allow auth and authorization actions/entities in audit_log."""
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


def downgrade() -> None:
    """Restore original audit_log check constraints."""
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
        "'timeout', 'reconcile')",
    )
    op.create_check_constraint(
        "audit_log_entity_check",
        "audit_log",
        "entity_type IN ('agent', 'execution', 'recovery_action', 'recovery_proposal', "
        "'model_version', 'rca_report')",
    )
