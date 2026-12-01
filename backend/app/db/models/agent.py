"""Agent model definition.

Complies with DATABASE_SCHEMA.md Section 3.1.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class Agent(Base):
    """Registered AI agent definitions."""

    __tablename__ = "agents"

    __table_args__ = (
        UniqueConstraint("name", name="agents_name_unique"),
        CheckConstraint(
            "type IN ('langgraph', 'react', 'custom', 'openai_functions', 'crewai')",
            name="agents_type_check",
        ),
    )

    agent_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    type: Mapped[str] = mapped_column(String(100), nullable=False)
    config: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    executions: Mapped[list[Execution]] = relationship(  # noqa: F821
        "Execution",
        back_populates="agent",
        cascade="all, delete-orphan",
    )

