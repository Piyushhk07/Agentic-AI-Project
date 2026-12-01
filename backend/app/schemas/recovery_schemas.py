"""Recovery action schemas."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class RecoveryActionResponse(BaseModel):
    """Schema representing an autonomous recovery attempt."""

    model_config = ConfigDict(from_attributes=True)

    action_id: uuid.UUID
    execution_id: uuid.UUID
    strategy_type: str
    status: Literal["pending", "awaiting_approval", "running", "succeeded", "failed", "cancelled"]
    preconditions: dict[str, Any]
    outcome: dict[str, Any] | None = None
    started_at: datetime
    completed_at: datetime | None = None
    approved_by: str | None = None

