"""Add shadow_predictions table for read-only in-flight checkpoint predictions.

Revision ID: 002_add_shadow_predictions
Revises: 001_initial_schema
Create Date: 2026-12-01 23:10:00.000000+00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "002_add_shadow_predictions"
down_revision: str | None = "001_initial_schema"
branch_labels: str | tuple[str, ...] | None = None
depends_on: str | tuple[str, ...] | None = None


def upgrade() -> None:
    """Create shadow_predictions table with idempotency constraint and indexes."""
    op.create_table(
        "shadow_predictions",
        sa.Column("prediction_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("execution_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("agent_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("checkpoint_policy", sa.String(length=32), nullable=False),
        sa.Column("checkpoint_timestamp", sa.DateTime(timezone=True), nullable=False),
        sa.Column("checkpoint_step", sa.Integer(), nullable=False),
        sa.Column("raw_probability", sa.Float(), nullable=True),
        sa.Column("calibrated_probability", sa.Float(), nullable=True),
        sa.Column("threshold", sa.Float(), nullable=False),
        sa.Column("alert_decision", sa.Boolean(), nullable=False),
        sa.Column("model_version", sa.String(length=100), nullable=False),
        sa.Column("feature_schema_version", sa.String(length=50), nullable=False),
        sa.Column("inference_duration_ms", sa.Float(), nullable=True),
        sa.Column("prediction_status", sa.String(length=32), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "checkpoint_policy IN ('early_step_2', 'mid_50pct')",
            name="shadow_predictions_policy_check",
        ),
        sa.CheckConstraint(
            "prediction_status IN ('succeeded', 'failed', 'skipped')",
            name="shadow_predictions_status_check",
        ),
        sa.CheckConstraint(
            "raw_probability IS NULL OR (raw_probability >= 0.0 AND raw_probability <= 1.0)",
            name="shadow_predictions_raw_prob_check",
        ),
        sa.CheckConstraint(
            "calibrated_probability IS NULL OR "
            "(calibrated_probability >= 0.0 AND calibrated_probability <= 1.0)",
            name="shadow_predictions_cal_prob_check",
        ),
        sa.ForeignKeyConstraint(
            ["agent_id"],
            ["agents.agent_id"],
            name="fk_shadow_predictions_agent_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["execution_id"],
            ["executions.execution_id"],
            name="fk_shadow_predictions_execution_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("prediction_id", name=op.f("pk_shadow_predictions")),
        sa.UniqueConstraint(
            "execution_id",
            "checkpoint_policy",
            name="uq_shadow_predictions_exec_policy",
        ),
    )
    op.create_index(
        "idx_shadow_predictions_exec_time",
        "shadow_predictions",
        ["execution_id", "checkpoint_timestamp"],
    )
    op.create_index(
        "idx_shadow_predictions_agent_time",
        "shadow_predictions",
        ["agent_id", "created_at"],
    )
    op.create_index(
        "idx_shadow_predictions_alert_time",
        "shadow_predictions",
        ["alert_decision", "created_at"],
    )
    op.create_index(
        "idx_shadow_predictions_model_version",
        "shadow_predictions",
        ["model_version"],
    )


def downgrade() -> None:
    """Drop shadow_predictions table and its indexes."""
    op.drop_index("idx_shadow_predictions_model_version", table_name="shadow_predictions")
    op.drop_index("idx_shadow_predictions_alert_time", table_name="shadow_predictions")
    op.drop_index("idx_shadow_predictions_agent_time", table_name="shadow_predictions")
    op.drop_index("idx_shadow_predictions_exec_time", table_name="shadow_predictions")
    op.drop_table("shadow_predictions")

