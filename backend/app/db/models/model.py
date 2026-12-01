"""Model version registry model.

Complies with DATABASE_SCHEMA.md Section 3.9.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ModelVersion(Base):
    """Lifecycle tracking for trained ML and anomaly detection models."""

    __tablename__ = "model_versions"

    __table_args__ = (
        UniqueConstraint("model_type", "version", name="model_versions_unique_version"),
        CheckConstraint(
            "model_type IN ('failure_predictor', 'anomaly_detector', 'rca_classifier', 'embedding_model')",
            name="model_versions_type_check",
        ),
        Index("idx_model_versions_metrics_gin", "metrics", postgresql_using="gin"),
        # Partial unique index ensuring at most one active model per model_type
        Index(
            "model_versions_one_active_per_type",
            "model_type",
            unique=True,
            postgresql_where="is_active = TRUE",
        ),
    )

    model_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    model_type: Mapped[str] = mapped_column(String(100), nullable=False)
    version: Mapped[str] = mapped_column(String(100), nullable=False)
    artifact_path: Mapped[str] = mapped_column(Text, nullable=False)
    metrics: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    trained_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

