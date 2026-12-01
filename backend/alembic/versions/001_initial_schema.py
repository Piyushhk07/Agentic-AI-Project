"""Initial database schema migration creating all 10 core tables.

Revision ID: 001_initial_schema
Revises: None
Create Date: 2026-11-19
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from pgvector.sqlalchemy import Vector

revision: str = "001_initial_schema"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 0. Enable pgvector and uuid extensions
    op.execute('CREATE EXTENSION IF NOT EXISTS "uuid-ossp";')
    op.execute('CREATE EXTENSION IF NOT EXISTS vector;')

    # 1. agents table
    op.create_table(
        "agents",
        sa.Column("agent_id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("type", sa.String(100), nullable=False),
        sa.Column("config", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("name", name="agents_name_unique"),
        sa.CheckConstraint(
            "type IN ('langgraph', 'react', 'custom', 'openai_functions', 'crewai')",
            name="agents_type_check",
        ),
    )
    op.create_index("idx_agents_config_gin", "agents", ["config"], postgresql_using="gin")

    # 2. executions table
    op.create_table(
        "executions",
        sa.Column("execution_id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("agent_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("agents.agent_id", ondelete="RESTRICT", name="fk_executions_agent_id"), nullable=False),
        sa.Column("task_id", sa.String(255), nullable=False),
        sa.Column("status", sa.String(50), nullable=False, server_default="pending"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("outcome", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'succeeded', 'failed', 'cancelled', 'timeout')",
            name="executions_status_check",
        ),
        sa.CheckConstraint(
            "completed_at IS NULL OR completed_at >= started_at",
            name="executions_completion_logic",
        ),
    )
    op.create_index("idx_executions_agent_id", "executions", ["agent_id"])
    op.create_index("idx_executions_status", "executions", ["status"])

    # 3. execution_steps table
    op.create_table(
        "execution_steps",
        sa.Column("step_id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("execution_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("executions.execution_id", ondelete="CASCADE", name="fk_execution_steps_execution_id"), nullable=False),
        sa.Column("step_number", sa.Integer(), nullable=False),
        sa.Column("step_type", sa.String(100), nullable=False),
        sa.Column("input", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("output", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("execution_id", "step_number", name="execution_steps_unique_step"),
        sa.CheckConstraint(
            "step_type IN ('plan', 'retrieve', 'generate', 'validate', 'tool_call', 'aggregate', 'reflect', 'finalize')",
            name="execution_steps_type_check",
        ),
        sa.CheckConstraint("latency_ms >= 0", name="execution_steps_latency_check"),
    )
    op.create_index("idx_execution_steps_execution_id", "execution_steps", ["execution_id", "step_number"])

    # 4. tool_calls table
    op.create_table(
        "tool_calls",
        sa.Column("tool_call_id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("execution_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("executions.execution_id", ondelete="CASCADE", name="fk_tool_calls_execution_id"), nullable=False),
        sa.Column("step_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("execution_steps.step_id", ondelete="SET NULL", name="fk_tool_calls_step_id"), nullable=True),
        sa.Column("tool_name", sa.String(255), nullable=False),
        sa.Column("arguments", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("response", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("success", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("called_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "success = TRUE OR error_message IS NOT NULL",
            name="tool_calls_success_error_check",
        ),
        sa.CheckConstraint("latency_ms >= 0", name="tool_calls_latency_check"),
    )
    op.create_index("idx_tool_calls_execution_id", "tool_calls", ["execution_id"])
    op.create_index("idx_tool_calls_tool_name", "tool_calls", ["tool_name"])

    # 5. telemetry_events table (partitioned by range)
    op.execute("""
    CREATE TABLE telemetry_events (
        event_id UUID NOT NULL DEFAULT gen_random_uuid(),
        execution_id UUID NOT NULL,
        event_type VARCHAR(100) NOT NULL,
        payload JSONB NOT NULL DEFAULT '{}'::jsonb,
        severity VARCHAR(20) NOT NULL DEFAULT 'info',
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        CONSTRAINT telemetry_events_pk PRIMARY KEY (event_id, created_at),
        CONSTRAINT telemetry_events_severity_check CHECK (
            severity IN ('debug', 'info', 'warning', 'error', 'critical')
        ),
        CONSTRAINT telemetry_events_type_check CHECK (
            event_type IN (
                'token_count', 'latency_spike', 'context_window_warning',
                'model_timeout', 'tool_retry', 'rate_limit_hit', 'memory_snapshot',
                'step_start', 'step_end', 'execution_start', 'execution_end',
                'error_raised', 'recovery_triggered'
            )
        )
    ) PARTITION BY RANGE (created_at);
    """)
    # Default partition and initial monthly partition
    op.execute("CREATE TABLE telemetry_events_default PARTITION OF telemetry_events DEFAULT;")
    op.execute("""
    CREATE TABLE telemetry_events_2026_11 PARTITION OF telemetry_events
    FOR VALUES FROM ('2026-11-01 00:00:00+00') TO ('2026-12-01 00:00:00+00');
    """)
    op.create_index("idx_telemetry_events_execution_id", "telemetry_events", ["execution_id", "created_at"])
    op.create_index("idx_telemetry_events_payload_gin", "telemetry_events", ["payload"], postgresql_using="gin")

    # 6. failure_predictions table
    op.create_table(
        "failure_predictions",
        sa.Column("prediction_id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("execution_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("executions.execution_id", ondelete="CASCADE", name="fk_failure_predictions_execution_id"), nullable=False),
        sa.Column("failure_probability", sa.Float(), nullable=False),
        sa.Column("risk_category", sa.String(50), nullable=False),
        sa.Column("features_used", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("model_version", sa.String(100), nullable=False),
        sa.Column("predicted_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("failure_probability BETWEEN 0.0 AND 1.0", name="failure_predictions_prob_check"),
        sa.CheckConstraint("risk_category IN ('low', 'medium', 'high', 'critical')", name="failure_predictions_risk_check"),
    )
    op.create_index("idx_failure_predictions_exec_time", "failure_predictions", ["execution_id", "predicted_at"])
    op.create_index("idx_failure_predictions_features_gin", "failure_predictions", ["features_used"], postgresql_using="gin")

    # 7. rca_reports table
    op.create_table(
        "rca_reports",
        sa.Column("report_id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("execution_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("executions.execution_id", ondelete="CASCADE", name="fk_rca_reports_execution_id"), nullable=False),
        sa.Column("failure_type", sa.String(100), nullable=False),
        sa.Column("root_cause", sa.Text(), nullable=False),
        sa.Column("evidence", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("diagnosed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("llm_assisted", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("root_cause_embedding", Vector(384), nullable=True),
        sa.UniqueConstraint("execution_id", name="rca_reports_one_per_execution"),
        sa.CheckConstraint(
            "failure_type IN ('tool_timeout', 'context_overflow', 'infinite_loop', 'model_error', "
            "'rate_limit_exhaustion', 'hallucination', 'dependency_failure', "
            "'configuration_error', 'resource_exhaustion', 'unknown')",
            name="rca_reports_failure_type_check",
        ),
        sa.CheckConstraint("confidence BETWEEN 0.0 AND 1.0", name="rca_reports_confidence_check"),
    )
    op.create_index("idx_rca_reports_evidence_gin", "rca_reports", ["evidence"], postgresql_using="gin")

    # 8. recovery_actions table
    op.create_table(
        "recovery_actions",
        sa.Column("action_id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("execution_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("executions.execution_id", ondelete="CASCADE", name="fk_recovery_actions_execution_id"), nullable=False),
        sa.Column("strategy_type", sa.String(100), nullable=False),
        sa.Column("status", sa.String(50), nullable=False, server_default="pending"),
        sa.Column("preconditions", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("outcome", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("approved_by", sa.String(255), nullable=True),
        sa.CheckConstraint(
            "strategy_type IN ('retry', 'retry_with_backoff', 'fallback_model', 'reduce_context', "
            "'skip_step', 'human_escalation', 'circuit_break', 'checkpoint_resume')",
            name="recovery_actions_strategy_check",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'awaiting_approval', 'running', 'succeeded', 'failed', 'cancelled')",
            name="recovery_actions_status_check",
        ),
        sa.CheckConstraint(
            "completed_at IS NULL OR completed_at >= started_at",
            name="recovery_actions_completion_logic",
        ),
    )
    op.create_index("idx_recovery_actions_exec_status", "recovery_actions", ["execution_id", "status"])

    # 9. model_versions table
    op.create_table(
        "model_versions",
        sa.Column("model_id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("model_type", sa.String(100), nullable=False),
        sa.Column("version", sa.String(100), nullable=False),
        sa.Column("artifact_path", sa.Text(), nullable=False),
        sa.Column("metrics", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("trained_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.UniqueConstraint("model_type", "version", name="model_versions_unique_version"),
        sa.CheckConstraint(
            "model_type IN ('failure_predictor', 'anomaly_detector', 'rca_classifier', 'embedding_model')",
            name="model_versions_type_check",
        ),
    )
    op.create_index("idx_model_versions_metrics_gin", "model_versions", ["metrics"], postgresql_using="gin")
    op.create_index(
        "model_versions_one_active_per_type",
        "model_versions",
        ["model_type"],
        unique=True,
        postgresql_where=sa.text("is_active = TRUE"),
    )

    # 10. audit_log table
    op.create_table(
        "audit_log",
        sa.Column("log_id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("entity_type", sa.String(100), nullable=False),
        sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("action", sa.String(50), nullable=False),
        sa.Column("actor", sa.String(255), nullable=False),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "action IN ('create', 'update', 'delete', 'approve', 'reject', 'activate', 'deactivate')",
            name="audit_log_action_check",
        ),
        sa.CheckConstraint(
            "entity_type IN ('agent', 'execution', 'recovery_action', 'model_version', 'rca_report')",
            name="audit_log_entity_check",
        ),
    )
    op.create_index("idx_audit_log_entity", "audit_log", ["entity_type", "entity_id", "created_at"])


def downgrade() -> None:
    op.drop_table("audit_log")
    op.drop_table("model_versions")
    op.drop_table("recovery_actions")
    op.drop_table("rca_reports")
    op.drop_table("failure_predictions")
    op.execute("DROP TABLE IF EXISTS telemetry_events CASCADE;")
    op.drop_table("tool_calls")
    op.drop_table("execution_steps")
    op.drop_table("executions")
    op.drop_table("agents")

