"""Root Cause Analysis report model with pgvector embedding support.

Complies with DATABASE_SCHEMA.md Section 3.7 and Section 6.
Calibrated for 384-dimensional CPU embeddings (all-MiniLM-L6-v2).
"""

from __future__ import annotations

import uuid
from datetime import datetime

try:
    from pgvector.sqlalchemy import Vector
except ImportError:
    # Graceful fallback when pgvector Python package is not yet installed in host environment
    from sqlalchemy.types import UserDefinedType

    class Vector(UserDefinedType):  # type: ignore[no-redef]
        """Fallback Vector type for schema generation when pgvector is not installed."""

        def __init__(self, dim: int = 384) -> None:
            self.dim = dim

        def get_col_spec(self, **kw: object) -> str:
            return f"vector({self.dim})"
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class RcaReport(Base):
    """Post-mortem Root Cause Analysis report with semantic vector embedding."""

    __tablename__ = "rca_reports"

    __table_args__ = (
        UniqueConstraint("execution_id", name="rca_reports_one_per_execution"),
        CheckConstraint(
            "failure_type IN ('tool_timeout', 'context_overflow', 'infinite_loop', 'model_error', "
            "'rate_limit_exhaustion', 'hallucination', 'dependency_failure', "
            "'configuration_error', 'resource_exhaustion', 'unknown')",
            name="rca_reports_failure_type_check",
        ),
        CheckConstraint("confidence BETWEEN 0.0 AND 1.0", name="rca_reports_confidence_check"),
        Index("idx_rca_reports_evidence_gin", "evidence", postgresql_using="gin"),
    )

    report_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    execution_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("executions.execution_id", ondelete="CASCADE", name="fk_rca_reports_execution_id"),
        nullable=False,
    )
    failure_type: Mapped[str] = mapped_column(String(100), nullable=False)
    root_cause: Mapped[str] = mapped_column(Text, nullable=False)
    evidence: Mapped[list[dict]] = mapped_column(JSONB, nullable=False, default=list)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    diagnosed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    llm_assisted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    # pgvector column for semantic similarity search over historical failures
    # Calibrated to 384 dimensions for all-MiniLM-L6-v2 (CPU-friendly, ~90 MB RAM, 0 MB VRAM)
    root_cause_embedding: Mapped[list[float] | None] = mapped_column(
        Vector(384),
        nullable=True,
    )

    execution: Mapped[Execution] = relationship("Execution", back_populates="rca_report")  # noqa: F821
