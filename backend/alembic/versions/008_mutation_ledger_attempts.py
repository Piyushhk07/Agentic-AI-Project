"""Add simulator_mutations durable ledger and recovery_execution_attempts.

Revision ID: 008_mutation_ledger_attempts
Revises: 007_persistent_sim_approvals
Create Date: 2026-12-02 00:20:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "008_mutation_ledger_attempts"
down_revision: str | None = "007_persistent_sim_approvals"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create recovery_execution_attempts and simulator_mutations tables."""
    op.create_table(
        "recovery_execution_attempts",
        sa.Column("attempt_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("recovery_action_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=255), nullable=False),
        sa.Column("attempt_status", sa.String(length=32), nullable=False),
        sa.Column("mutation_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("error_details", sa.Text(), nullable=True),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "attempt_status IN ('started', 'succeeded', 'failed', "
            "'timed_out', 'cancelled', 'unknown_outcome')",
            name=op.f("ck_recovery_execution_attempts_attempt_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["recovery_action_id"],
            ["recovery_actions.action_id"],
            name=op.f("fk_recovery_execution_attempts_recovery_action_id_recovery_actions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("attempt_id", name=op.f("pk_recovery_execution_attempts")),
        sa.UniqueConstraint(
            "idempotency_key",
            name=op.f("uq_recovery_execution_attempts_idempotency_key"),
        ),
    )
    op.create_index(
        op.f("ix_recovery_execution_attempts_recovery_action_id"),
        "recovery_execution_attempts",
        ["recovery_action_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_recovery_execution_attempts_mutation_id"),
        "recovery_execution_attempts",
        ["mutation_id"],
        unique=False,
    )

    op.create_table(
        "simulator_mutations",
        sa.Column("mutation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("recovery_action_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("attempt_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("proposal_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("proposal_version", sa.Integer(), nullable=False),
        sa.Column("approved_content_hash", sa.String(length=128), nullable=False),
        sa.Column("idempotency_key", sa.String(length=255), nullable=False),
        sa.Column("simulator_execution_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("mutation_type", sa.String(length=64), nullable=False),
        sa.Column("target_resource", sa.String(length=255), nullable=False),
        sa.Column("pre_state_version", sa.Integer(), nullable=False),
        sa.Column("post_state_version", sa.Integer(), nullable=False),
        sa.Column("prior_state", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("resulting_state", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("mutation_status", sa.String(length=32), nullable=False),
        sa.Column("reversed_by_mutation_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("committed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reversed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "mutation_status IN ('prepared', 'committed', 'reversed', "
            "'failed', 'unknown_outcome')",
            name=op.f("ck_simulator_mutations_mutation_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["attempt_id"],
            ["recovery_execution_attempts.attempt_id"],
            name=op.f("fk_simulator_mutations_attempt_id_recovery_execution_attempts"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["proposal_id"],
            ["recovery_proposals.proposal_id"],
            name=op.f("fk_simulator_mutations_proposal_id_recovery_proposals"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["recovery_action_id"],
            ["recovery_actions.action_id"],
            name=op.f("fk_simulator_mutations_recovery_action_id_recovery_actions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["reversed_by_mutation_id"],
            ["simulator_mutations.mutation_id"],
            name=op.f("fk_simulator_mutations_reversed_by_mutation_id_simulator_mutations"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["simulator_execution_id"],
            ["executions.execution_id"],
            name=op.f("fk_simulator_mutations_simulator_execution_id_executions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("mutation_id", name=op.f("pk_simulator_mutations")),
        sa.UniqueConstraint(
            "idempotency_key",
            name=op.f("uq_simulator_mutations_idempotency_key"),
        ),
    )
    op.create_index(
        op.f("ix_simulator_mutations_recovery_action_id"),
        "simulator_mutations",
        ["recovery_action_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_simulator_mutations_attempt_id"),
        "simulator_mutations",
        ["attempt_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_simulator_mutations_proposal_id"),
        "simulator_mutations",
        ["proposal_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_simulator_mutations_simulator_execution_id"),
        "simulator_mutations",
        ["simulator_execution_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_simulator_mutations_mutation_status"),
        "simulator_mutations",
        ["mutation_status"],
        unique=False,
    )


def downgrade() -> None:
    """Drop simulator_mutations and recovery_execution_attempts tables."""
    op.drop_index(
        op.f("ix_simulator_mutations_mutation_status"),
        table_name="simulator_mutations",
    )
    op.drop_index(
        op.f("ix_simulator_mutations_simulator_execution_id"),
        table_name="simulator_mutations",
    )
    op.drop_index(
        op.f("ix_simulator_mutations_proposal_id"),
        table_name="simulator_mutations",
    )
    op.drop_index(
        op.f("ix_simulator_mutations_attempt_id"),
        table_name="simulator_mutations",
    )
    op.drop_index(
        op.f("ix_simulator_mutations_recovery_action_id"),
        table_name="simulator_mutations",
    )
    op.drop_table("simulator_mutations")

    op.drop_index(
        op.f("ix_recovery_execution_attempts_mutation_id"),
        table_name="recovery_execution_attempts",
    )
    op.drop_index(
        op.f("ix_recovery_execution_attempts_recovery_action_id"),
        table_name="recovery_execution_attempts",
    )
    op.drop_table("recovery_execution_attempts")
