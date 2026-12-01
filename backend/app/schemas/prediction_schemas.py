"""Failure prediction request and response schemas."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class FailurePredictionResponse(BaseModel):
    """Schema representing an ML failure probability score."""

    model_config = ConfigDict(from_attributes=True, protected_namespaces=())

    prediction_id: uuid.UUID
    execution_id: uuid.UUID
    failure_probability: float = Field(..., ge=0.0, le=1.0)
    risk_category: Literal["low", "medium", "high", "critical"]
    features_used: dict[str, Any]
    model_version: str
    predicted_at: datetime

