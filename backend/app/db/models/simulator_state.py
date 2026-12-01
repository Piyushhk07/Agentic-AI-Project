"""Persistent PostgreSQL simulator state model for Task 1.6.2.1.

Replaces process-local SimulatorSandboxState so sandboxed recovery mutations
survive restarts, are visible across multiple workers, and use optimistic
versioning + row-level locking to prevent conflicting overwrites.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class SimulatorState(Base):
    """Database-backed isolated simulator state per execution."""

    __tablename__ = "simulator_states"

    execution_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "executions.execution_id",
            ondelete="CASCADE",
            name="fk_simulator_states_execution_id",
        ),
        primary_key=True,
    )
    state_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    tool_timeouts_ms: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    cooldowns: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    fallback_selections: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    suspended_tools: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    manual_investigations: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    retry_outcomes: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

