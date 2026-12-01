"""Telemetry event model.

Complies with DATABASE_SCHEMA.md Section 3.5.
Note: telemetry_events uses composite PK (event_id, created_at) to support range partitioning.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Index, String, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class TelemetryEvent(Base):
    """High-throughput event stream table for agent execution telemetry."""

    __tablename__ = "telemetry_events"

    __table_args__ = (
        CheckConstraint(
            "severity IN ('debug', 'info', 'warning', 'error', 'critical')",
            name="telemetry_events_severity_check",
        ),
        CheckConstraint(
            "event_type IN ('token_count', 'latency_spike', 'context_window_warning', "
            "'model_timeout', 'tool_retry', 'rate_limit_hit', 'memory_snapshot', "
            "'step_start', 'step_end', 'execution_start', 'execution_end', "
            "'error_raised', 'recovery_triggered')",
            name="telemetry_events_type_check",
        ),
        Index("idx_telemetry_events_execution_id", "execution_id", "created_at"),
        Index("idx_telemetry_events_payload_gin", "payload", postgresql_using="gin"),
        # Partitioning specification is configured via DDL in PostgreSQL
        {"postgresql_partition_by": "RANGE (created_at)"},
    )

    event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        primary_key=True,
        server_default=func.now(),
    )
    execution_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
    )
    event_type: Mapped[str] = mapped_column(String(100), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    severity: Mapped[str] = mapped_column(String(20), nullable=False, default="info")

