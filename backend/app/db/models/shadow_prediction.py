"""Shadow-mode in-flight checkpoint prediction ORM model.

Stores read-only shadow predictions separately from confirmed execution outcomes
and legacy failure_predictions. Enforces idempotency per (execution_id, checkpoint_policy).
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ShadowPrediction(Base):
    """Read-only shadow-mode failure risk prediction at an execution checkpoint."""

    __tablename__ = "shadow_predictions"

    __table_args__ = (
        UniqueConstraint(
            "execution_id",
            "checkpoint_policy",
            name="uq_shadow_predictions_exec_policy",
        ),
        CheckConstraint(
            "checkpoint_policy IN ('early_step_2', 'mid_50pct')",
            name="shadow_predictions_policy_check",
        ),
        CheckConstraint(
            "prediction_status IN ('succeeded', 'failed', 'skipped')",
            name="shadow_predictions_status_check",
        ),
        CheckConstraint(
            "raw_probability IS NULL OR (raw_probability >= 0.0 AND raw_probability <= 1.0)",
            name="shadow_predictions_raw_prob_check",
        ),
        CheckConstraint(
            "calibrated_probability IS NULL OR "
            "(calibrated_probability >= 0.0 AND calibrated_probability <= 1.0)",
            name="shadow_predictions_cal_prob_check",
        ),
        Index("idx_shadow_predictions_exec_time", "execution_id", "checkpoint_timestamp"),
        Index("idx_shadow_predictions_agent_time", "agent_id", "created_at"),
        Index("idx_shadow_predictions_alert_time", "alert_decision", "created_at"),
        Index("idx_shadow_predictions_model_version", "model_version"),
    )

    prediction_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    execution_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "executions.execution_id",
            ondelete="CASCADE",
            name="fk_shadow_predictions_execution_id",
        ),
        nullable=False,
    )
    agent_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "agents.agent_id",
            ondelete="CASCADE",
            name="fk_shadow_predictions_agent_id",
        ),
        nullable=False,
    )
    checkpoint_policy: Mapped[str] = mapped_column(String(32), nullable=False)
    checkpoint_timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    checkpoint_step: Mapped[int] = mapped_column(Integer, nullable=False)
    raw_probability: Mapped[float | None] = mapped_column(Float, nullable=True)
    calibrated_probability: Mapped[float | None] = mapped_column(Float, nullable=True)
    threshold: Mapped[float] = mapped_column(Float, nullable=False)
    alert_decision: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    model_version: Mapped[str] = mapped_column(String(100), nullable=False)
    feature_schema_version: Mapped[str] = mapped_column(String(50), nullable=False)
    inference_duration_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    prediction_status: Mapped[str] = mapped_column(String(32), nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

