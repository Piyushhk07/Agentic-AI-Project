"""Add recovery_proposals table and extend audit_log constraints for Task 1.6.1.

Revision ID: 005_add_recovery_proposals
Revises: 004_rca_provisional_lifecycle
Create Date: 2026-12-01 23:50:00.000000+00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "005_add_recovery_proposals"
down_revision: str | None = "004_rca_provisional_lifecycle"
branch_labels: str | tuple[str, ...] | None = None
depends_on: str | tuple[str, ...] | None = None


def upgrade() -> None:
    """Create recovery_proposals table and extend audit_log check constraints."""
    op.drop_constraint("audit_log_action_check", "audit_log", type_="check")
    op.drop_constraint("audit_log_entity_check", "audit_log", type_="check")

    op.create_check_constraint(
        "audit_log_action_check",
        "audit_log",
        "action IN ('create', 'update', 'delete', 'approve', 'reject', "
        "'activate', 'deactivate', 'cancel', 'expire', 'supersede', 'invalid_approval')",
    )
    op.create_check_constraint(
        "audit_log_entity_check",
        "audit_log",
        "entity_type IN ('agent', 'execution', 'recovery_action', 'recovery_proposal', "
        "'model_version', 'rca_report')",
    )

    op.create_table(
        "recovery_proposals",
        sa.Column("proposal_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("execution_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("rca_report_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("proposal_version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("strategy_id", sa.String(length=100), nullable=False),
        sa.Column("failure_category", sa.String(length=100), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column(
            "supporting_evidence_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "preconditions",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("expected_benefit", sa.Text(), nullable=False),
        sa.Column(
            "potential_risks",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("risk_score", sa.Float(), nullable=False),
        sa.Column("risk_level", sa.String(length=16), nullable=False),
        sa.Column("approval_requirement", sa.String(length=64), nullable=False),
        sa.Column(
            "risk_breakdown",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "proposal_status",
            sa.String(length=32),
            server_default="pending_approval",
            nullable=False,
        ),
        sa.Column("reviewer_id", sa.String(length=255), nullable=True),
        sa.Column("decision_reason", sa.Text(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("superseded_by_proposal_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "risk_score >= 0.0 AND risk_score <= 1.0",
            name="recovery_proposals_risk_score_check",
        ),
        sa.CheckConstraint(
            "risk_level IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL')",
            name="recovery_proposals_risk_level_check",
        ),
        sa.CheckConstraint(
            "proposal_status IN ('proposed', 'pending_approval', 'approved', "
            "'rejected', 'cancelled', 'expired', 'superseded', 'blocked')",
            name="recovery_proposals_status_check",
        ),
        sa.ForeignKeyConstraint(
            ["execution_id"],
            ["executions.execution_id"],
            name="fk_recovery_proposals_execution_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["rca_report_id"],
            ["rca_reports.report_id"],
            name="fk_recovery_proposals_rca_report_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["superseded_by_proposal_id"],
            ["recovery_proposals.proposal_id"],
            name="fk_recovery_proposals_superseded_by",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("proposal_id", name=op.f("pk_recovery_proposals")),
    )
    op.create_index(
        "idx_recovery_proposals_exec_status",
        "recovery_proposals",
        ["execution_id", "proposal_status"],
    )
    op.create_index("idx_recovery_proposals_rca", "recovery_proposals", ["rca_report_id"])
    op.create_index(
        "idx_recovery_proposals_risk_status",
        "recovery_proposals",
        ["risk_level", "proposal_status"],
    )
    op.create_index(
        "uq_recovery_proposals_active_rca",
        "recovery_proposals",
        ["rca_report_id"],
        unique=True,
        postgresql_where=sa.text("proposal_status IN ('proposed', 'pending_approval')"),
    )


def downgrade() -> None:
    """Drop recovery_proposals and restore audit_log check constraints."""
    op.drop_index("uq_recovery_proposals_active_rca", table_name="recovery_proposals")
    op.drop_index("idx_recovery_proposals_risk_status", table_name="recovery_proposals")
    op.drop_index("idx_recovery_proposals_rca", table_name="recovery_proposals")
    op.drop_index("idx_recovery_proposals_exec_status", table_name="recovery_proposals")
    op.drop_table("recovery_proposals")

    op.drop_constraint("audit_log_entity_check", "audit_log", type_="check")
    op.drop_constraint("audit_log_action_check", "audit_log", type_="check")
    op.create_check_constraint(
        "audit_log_action_check",
        "audit_log",
        "action IN ('create', 'update', 'delete', 'approve', 'reject', 'activate', 'deactivate')",
    )
    op.create_check_constraint(
        "audit_log_entity_check",
        "audit_log",
        "entity_type IN ('agent', 'execution', 'recovery_action', 'model_version', 'rca_report')",
    )

