"""Unit tests for SQLAlchemy ORM models schema registration."""

from __future__ import annotations

from app.db.base import Base
import app.db.models  # noqa: F401


def test_all_10_tables_registered_in_metadata() -> None:
    """Verify that all 10 tables documented in DATABASE_SCHEMA.md are registered."""
    expected_tables = {
        "agents",
        "executions",
        "execution_steps",
        "tool_calls",
        "telemetry_events",
        "failure_predictions",
        "rca_reports",
        "recovery_actions",
        "model_versions",
        "audit_log",
    }
    actual_tables = set(Base.metadata.tables.keys())
    assert expected_tables.issubset(actual_tables), f"Missing tables: {expected_tables - actual_tables}"


def test_rca_reports_embedding_column() -> None:
    """Verify rca_reports table contains the 384-dim root_cause_embedding vector."""
    rca_table = Base.metadata.tables["rca_reports"]
    assert "root_cause_embedding" in rca_table.columns
    col = rca_table.columns["root_cause_embedding"]
    assert col.type.dim == 384

