"""Extend rca_reports for confirmed/predictive RCA and structured grounding.

Revision ID: 003_extend_rca_reports
Revises: 002_add_shadow_predictions
Create Date: 2026-12-01 23:28:00.000000+00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "003_extend_rca_reports"
down_revision: str | None = "002_add_shadow_predictions"
branch_labels: str | tuple[str, ...] | None = None
depends_on: str | tuple[str, ...] | None = None


def upgrade() -> None:
    """Add Task 1.5.1 columns, constraints, and indexes to rca_reports."""
    op.drop_constraint("rca_reports_one_per_execution", "rca_reports", type_="unique")
    op.drop_constraint("rca_reports_failure_type_check", "rca_reports", type_="check")

    op.add_column("rca_reports", sa.Column("agent_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.add_column(
        "rca_reports", sa.Column("prediction_id", postgresql.UUID(as_uuid=True), nullable=True)
    )
    op.add_column(
        "rca_reports",
        sa.Column(
            "analysis_type",
            sa.String(length=32),
            server_default="confirmed",
            nullable=False,
        ),
    )
    op.add_column(
        "rca_reports",
        sa.Column(
            "rca_status",
            sa.String(length=32),
            server_default="completed",
            nullable=False,
        ),
    )
    op.add_column(
        "rca_reports", sa.Column("failure_stage", sa.String(length=100), nullable=True)
    )
    op.add_column(
        "rca_reports",
        sa.Column("severity", sa.String(length=32), server_default="medium", nullable=False),
    )
    op.add_column(
        "rca_reports",
        sa.Column(
            "report_payload",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    op.add_column(
        "rca_reports",
        sa.Column(
            "analysis_method",
            sa.String(length=32),
            server_default="deterministic",
            nullable=False,
        ),
    )
    op.add_column("rca_reports", sa.Column("llm_model", sa.String(length=100), nullable=True))
    op.add_column(
        "rca_reports",
        sa.Column("evidence_cutoff_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "rca_reports",
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )

    op.create_foreign_key(
        "fk_rca_reports_agent_id",
        "rca_reports",
        "agents",
        ["agent_id"],
        ["agent_id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_rca_reports_prediction_id",
        "rca_reports",
        "shadow_predictions",
        ["prediction_id"],
        ["prediction_id"],
        ondelete="SET NULL",
    )
    op.create_unique_constraint(
        "uq_rca_reports_exec_type", "rca_reports", ["execution_id", "analysis_type"]
    )
    op.create_check_constraint(
        "rca_reports_analysis_type_check",
        "rca_reports",
        "analysis_type IN ('confirmed', 'predictive')",
    )
    op.create_check_constraint(
        "rca_reports_status_check",
        "rca_reports",
        "rca_status IN ('queued', 'processing', 'provisional', 'completed', 'inconclusive', 'failed')",
    )
    op.create_check_constraint(
        "rca_reports_method_check",
        "rca_reports",
        "analysis_method IN ('deterministic', 'llm_assisted', 'hybrid')",
    )
    op.create_index("idx_rca_reports_exec_type", "rca_reports", ["execution_id", "analysis_type"])
    op.create_index("idx_rca_reports_status_time", "rca_reports", ["rca_status", "diagnosed_at"])


def downgrade() -> None:
    """Revert rca_reports extensions."""
    op.drop_index("idx_rca_reports_status_time", table_name="rca_reports")
    op.drop_index("idx_rca_reports_exec_type", table_name="rca_reports")
    op.drop_constraint("rca_reports_method_check", "rca_reports", type_="check")
    op.drop_constraint("rca_reports_status_check", "rca_reports", type_="check")
    op.drop_constraint("rca_reports_analysis_type_check", "rca_reports", type_="check")
    op.drop_constraint("uq_rca_reports_exec_type", "rca_reports", type_="unique")
    op.drop_constraint("fk_rca_reports_prediction_id", "rca_reports", type_="foreignkey")
    op.drop_constraint("fk_rca_reports_agent_id", "rca_reports", type_="foreignkey")

    for col in (
        "updated_at",
        "evidence_cutoff_at",
        "llm_model",
        "analysis_method",
        "report_payload",
        "severity",
        "failure_stage",
        "rca_status",
        "analysis_type",
        "prediction_id",
        "agent_id",
    ):
        op.drop_column("rca_reports", col)

    op.create_unique_constraint("rca_reports_one_per_execution", "rca_reports", ["execution_id"])
    op.create_check_constraint(
        "rca_reports_failure_type_check",
        "rca_reports",
        "failure_type IN ('tool_timeout', 'context_overflow', 'infinite_loop', 'model_error', "
        "'rate_limit_exhaustion', 'hallucination', 'dependency_failure', "
        "'configuration_error', 'resource_exhaustion', 'unknown')",
    )

