"""Root Cause Analysis report schemas."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class RcaReportResponse(BaseModel):
    """Schema representing a structured Root Cause Analysis report."""

    model_config = ConfigDict(from_attributes=True)

    report_id: uuid.UUID
    execution_id: uuid.UUID
    failure_type: Literal[
        "tool_timeout",
        "context_overflow",
        "infinite_loop",
        "model_error",
        "rate_limit_exhaustion",
        "hallucination",
        "dependency_failure",
        "configuration_error",
        "resource_exhaustion",
        "unknown",
    ]
    root_cause: str
    evidence: list[dict[str, Any]]
    confidence: float = Field(..., ge=0.0, le=1.0)
    diagnosed_at: datetime
    llm_assisted: bool

