"""Root Cause Analysis report model with structured grounding and pgvector support.

Extends DATABASE_SCHEMA.md Section 3.7 for Task 1.5.1 (confirmed & predictive RCA,
provisional/completed statuses, evidence cutoff, and structured report payload).
"""

from __future__ import annotations

import uuid
from datetime import datetime

try:
    from pgvector.sqlalchemy import Vector
except ImportError:
    from sqlalchemy.types import UserDefinedType

    class Vector(UserDefinedType):  # type: ignore[no-redef]
        """Fallback Vector type for schema generation when pgvector is not installed."""

        def __init__(self, dim: int = 384) -> None:
            self.dim = dim

        def get_col_spec(self, **_kw: object) -> str:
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
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class RcaReport(Base):
    """Evidence-grounded Root Cause Analysis report (confirmed or predictive)."""

    __tablename__ = "rca_reports"

    __table_args__ = (
        CheckConstraint(
            "analysis_type IN ('confirmed', 'predictive')",
            name="rca_reports_analysis_type_check",
        ),
        CheckConstraint(
            "rca_status IN ('queued', 'processing', 'provisional', 'superseded', 'completed', "
            "'inconclusive', 'failed')",
            name="rca_reports_status_check",
        ),
        CheckConstraint(
            "analysis_method IN ('deterministic', 'llm_assisted', 'hybrid')",
            name="rca_reports_method_check",
        ),
        CheckConstraint("confidence BETWEEN 0.0 AND 1.0", name="rca_reports_confidence_check"),
        Index("idx_rca_reports_evidence_gin", "evidence", postgresql_using="gin"),
        Index("idx_rca_reports_exec_type", "execution_id", "analysis_type"),
        Index("idx_rca_reports_status_time", "rca_status", "diagnosed_at"),
        Index(
            "uq_rca_reports_confirmed_exec",
            "execution_id",
            unique=True,
            postgresql_where="analysis_type = 'confirmed'",
        ),
        Index(
            "uq_rca_reports_predictive_exec_policy",
            "execution_id",
            "checkpoint_policy",
            unique=True,
            postgresql_where="analysis_type = 'predictive'",
        ),
    )

    report_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    execution_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "executions.execution_id",
            ondelete="CASCADE",
            name="fk_rca_reports_execution_id",
        ),
        nullable=False,
    )
    agent_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "agents.agent_id",
            ondelete="SET NULL",
            name="fk_rca_reports_agent_id",
        ),
        nullable=True,
    )
    prediction_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "shadow_predictions.prediction_id",
            ondelete="SET NULL",
            name="fk_rca_reports_prediction_id",
        ),
        nullable=True,
    )
    checkpoint_policy: Mapped[str | None] = mapped_column(String(32), nullable=True)
    superseded_by_report_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "rca_reports.report_id",
            ondelete="SET NULL",
            name="fk_rca_reports_superseded_by",
        ),
        nullable=True,
    )
    analysis_type: Mapped[str] = mapped_column(String(32), nullable=False, default="confirmed")
    rca_status: Mapped[str] = mapped_column(String(32), nullable=False, default="completed")
    failure_stage: Mapped[str | None] = mapped_column(String(100), nullable=True)
    failure_type: Mapped[str] = mapped_column(String(100), nullable=False)
    severity: Mapped[str] = mapped_column(String(32), nullable=False, default="medium")
    root_cause: Mapped[str] = mapped_column(Text, nullable=False)
    evidence: Mapped[list[dict]] = mapped_column(JSONB, nullable=False, default=list)
    report_payload: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    analysis_method: Mapped[str] = mapped_column(
        String(32), nullable=False, default="deterministic"
    )
    llm_model: Mapped[str | None] = mapped_column(String(100), nullable=True)
    evidence_cutoff_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    diagnosed_at: Mapped[datetime] = mapped_column(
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
    llm_assisted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    root_cause_embedding: Mapped[list[float] | None] = mapped_column(
        Vector(384),
        nullable=True,
    )

    execution: Mapped[Execution] = relationship("Execution", back_populates="rca_report")  # noqa: F821
