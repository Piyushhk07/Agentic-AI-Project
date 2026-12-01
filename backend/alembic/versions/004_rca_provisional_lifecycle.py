"""Add provisional RCA lifecycle (checkpoint_policy, superseded_by_report_id, partial unique indexes).

Revision ID: 004_rca_provisional_lifecycle
Revises: 003_extend_rca_reports
Create Date: 2026-12-01 23:40:00.000000+00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "004_rca_provisional_lifecycle"
down_revision: str | None = "003_extend_rca_reports"
branch_labels: str | tuple[str, ...] | None = None
depends_on: str | tuple[str, ...] | None = None


def upgrade() -> None:
    """Support multi-checkpoint predictive RCA and superseded provisional linking."""
    op.drop_constraint("uq_rca_reports_exec_type", "rca_reports", type_="unique")
    op.drop_constraint("rca_reports_status_check", "rca_reports", type_="check")

    op.add_column("rca_reports", sa.Column("checkpoint_policy", sa.String(length=32), nullable=True))
    op.add_column(
        "rca_reports",
        sa.Column("superseded_by_report_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        "fk_rca_reports_superseded_by",
        "rca_reports",
        "rca_reports",
        ["superseded_by_report_id"],
        ["report_id"],
        ondelete="SET NULL",
    )
    op.create_check_constraint(
        "rca_reports_status_check",
        "rca_reports",
        "rca_status IN ('queued', 'processing', 'provisional', 'superseded', "
        "'completed', 'inconclusive', 'failed')",
    )
    op.create_index(
        "uq_rca_reports_confirmed_exec",
        "rca_reports",
        ["execution_id"],
        unique=True,
        postgresql_where=sa.text("analysis_type = 'confirmed'"),
    )
    op.create_index(
        "uq_rca_reports_predictive_exec_policy",
        "rca_reports",
        ["execution_id", "checkpoint_policy"],
        unique=True,
        postgresql_where=sa.text("analysis_type = 'predictive'"),
    )


def downgrade() -> None:
    """Revert provisional lifecycle columns and partial unique indexes."""
    op.drop_index("uq_rca_reports_predictive_exec_policy", table_name="rca_reports")
    op.drop_index("uq_rca_reports_confirmed_exec", table_name="rca_reports")
    op.drop_constraint("rca_reports_status_check", "rca_reports", type_="check")
    op.drop_constraint("fk_rca_reports_superseded_by", "rca_reports", type_="foreignkey")
    op.drop_column("rca_reports", "superseded_by_report_id")
    op.drop_column("rca_reports", "checkpoint_policy")

    op.create_check_constraint(
        "rca_reports_status_check",
        "rca_reports",
        "rca_status IN ('queued', 'processing', 'provisional', 'completed', 'inconclusive', 'failed')",
    )
    op.create_unique_constraint(
        "uq_rca_reports_exec_type", "rca_reports", ["execution_id", "analysis_type"]
    )

