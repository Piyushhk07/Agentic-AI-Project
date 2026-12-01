"""Pydantic v2 schemas for read-only shadow-mode in-flight failure predictions."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ShadowPredictionResponse(BaseModel):
    """Single read-only shadow prediction record."""

    model_config = ConfigDict(from_attributes=True, protected_namespaces=())

    prediction_id: uuid.UUID
    execution_id: uuid.UUID
    agent_id: uuid.UUID
    checkpoint_policy: str
    checkpoint_timestamp: datetime
    checkpoint_step: int
    raw_probability: float | None = None
    calibrated_probability: float | None = None
    threshold: float
    alert_decision: bool
    model_version: str
    feature_schema_version: str
    inference_duration_ms: float | None = None
    prediction_status: str
    error_message: str | None = None
    created_at: datetime
    shadow_mode: bool = Field(default=True, description="Always true; read-only shadow prediction")
    read_only: bool = Field(default=True, description="No autonomous recovery action is triggered")


class ShadowPredictionListResponse(BaseModel):
    """Paginated list of shadow predictions."""

    label: str = Field(default="SHADOW MODE — READ ONLY")
    total: int
    skip: int
    limit: int
    items: list[ShadowPredictionResponse]


class ShadowPredictionHealthResponse(BaseModel):
    """Model availability and shadow worker health status."""

    model_config = ConfigDict(protected_namespaces=())

    label: str = Field(default="SHADOW MODE — READ ONLY")
    shadow_enabled: bool
    model_available: bool
    model_version: str
    feature_schema_version: str
    variant_name: str
    feature_count: int
    threshold: float
    calibration_method: str
    load_time_ms: float | None = None
    load_error: str | None = None
    queue_depth: int = 0
    pending_events: int = 0
    worker_running: bool = False
    ingestion_time_limitation: str = Field(
        default=(
            "telemetry_events lacks an ingested_at column; point-in-time extraction "
            "filters by created_at <= T."
        )
    )


class ShadowPredictionOverviewResponse(BaseModel):
    """Aggregated shadow prediction observability metrics."""

    model_config = ConfigDict(protected_namespaces=())

    label: str = Field(default="SHADOW MODE — READ ONLY")
    shadow_enabled: bool
    model_available: bool
    model_version: str
    feature_schema_version: str
    threshold: float
    total_predictions: int
    predictions_by_policy: dict[str, int]
    alert_count: int
    error_count: int
    duplicate_event_count: int
    avg_inference_latency_ms: float | None = None
    p50_inference_latency_ms: float | None = None
    p95_inference_latency_ms: float | None = None
    queue_depth: int = 0
    pending_events: int = 0
    note: str = Field(
        default=(
            "A shadow alert is a probabilistic risk signal only, not a confirmed failure. "
            "No recovery actions are triggered."
        )
    )

