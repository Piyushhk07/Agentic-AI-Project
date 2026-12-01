"""Pydantic v2 schemas for evidence-grounded Root Cause Analysis (Task 1.5.1)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

AnalysisType = Literal["confirmed", "predictive"]
RcaStatusType = Literal[
    "queued", "processing", "provisional", "superseded", "completed", "inconclusive", "failed"
]
AnalysisMethodType = Literal["deterministic", "llm_assisted", "hybrid"]
SeverityType = Literal["low", "medium", "high", "critical"]


class EvidenceItem(BaseModel):
    """Single traceable evidence item collected from PostgreSQL records."""

    evidence_id: str
    evidence_type: str
    source_table: str
    source_record_id: str
    timestamp: datetime
    field_or_observation: str
    summary: str
    available_at_cutoff: bool = True
    relation_to_failure: Literal[
        "pre_failure", "at_failure", "post_failure", "in_flight_checkpoint", "context"
    ] = "context"


class RcaHypothesis(BaseModel):
    """Structured root-cause hypothesis grounded in collected evidence IDs."""

    category: str
    description: str
    supporting_evidence_ids: list[str] = Field(default_factory=list)
    contradicting_evidence_ids: list[str] = Field(default_factory=list)
    confidence: float = Field(..., ge=0.0, le=1.0)
    uncertainty_explanation: str
    diagnostic_checks: list[str] = Field(default_factory=list)


class TimelineEntry(BaseModel):
    """Chronological event entry in the RCA timeline."""

    timestamp: datetime
    source: str
    summary: str
    evidence_id: str


class SimilarCaseReference(BaseModel):
    """Optional historical similar RCA reference (never proof of current cause)."""

    report_id: uuid.UUID
    execution_id: uuid.UUID
    failure_type: str
    similarity_score: float = Field(..., ge=0.0, le=1.0)
    summary: str


class RcaStructuredPayload(BaseModel):
    """Structured diagnostic payload stored in rca_reports.report_payload."""

    primary_hypothesis: RcaHypothesis | None = None
    alternative_hypotheses: list[RcaHypothesis] = Field(default_factory=list)
    supporting_evidence_ids: list[str] = Field(default_factory=list)
    contradicting_evidence_ids: list[str] = Field(default_factory=list)
    timeline: list[TimelineEntry] = Field(default_factory=list)
    missing_evidence: list[str] = Field(default_factory=list)
    recommended_checks: list[str] = Field(default_factory=list)
    similar_cases: list[SimilarCaseReference] = Field(default_factory=list)
    rejected_hypotheses_count: int = 0
    recovered_after_transient_error: bool = False
    evidence_collection_ms: float | None = None
    llm_inference_ms: float | None = None
    total_duration_ms: float | None = None


class RcaReportResponse(BaseModel):
    """Full structured Root Cause Analysis report response."""

    model_config = ConfigDict(from_attributes=True)

    report_id: uuid.UUID
    execution_id: uuid.UUID
    agent_id: uuid.UUID | None = None
    prediction_id: uuid.UUID | None = None
    checkpoint_policy: str | None = None
    superseded_by_report_id: uuid.UUID | None = None
    analysis_type: AnalysisType = "confirmed"
    rca_status: RcaStatusType = "completed"
    failure_stage: str | None = None
    failure_type: str
    severity: str = "medium"
    root_cause: str
    evidence: list[dict[str, Any]]
    report_payload: dict[str, Any] = Field(default_factory=dict)
    confidence: float = Field(..., ge=0.0, le=1.0)
    analysis_method: AnalysisMethodType = "deterministic"
    llm_model: str | None = None
    evidence_cutoff_at: datetime | None = None
    diagnosed_at: datetime
    updated_at: datetime | None = None
    llm_assisted: bool
    read_only: bool = Field(default=True, description="RCA never triggers recovery actions")


class RcaListResponse(BaseModel):
    """Paginated list of RCA reports."""

    total: int
    skip: int
    limit: int
    items: list[RcaReportResponse]


class RcaEnqueueResponse(BaseModel):
    """Response returned when an RCA investigation is requested or queued."""

    execution_id: uuid.UUID
    analysis_type: AnalysisType
    rca_status: RcaStatusType
    report_id: uuid.UUID | None = None
    stream_message_id: str | None = None
    message: str


class RcaHealthResponse(BaseModel):
    """Availability status of RCA service, worker, and local Ollama LLM."""

    rca_enabled: bool
    ollama_available: bool
    ollama_model: str
    ollama_base_url: str
    pgvector_available: bool
    embedding_model_loaded: bool
    queue_depth: int = 0
    pending_events: int = 0
    worker_running: bool = False


class RcaOverviewResponse(BaseModel):
    """Observability summary for RCA pipeline."""

    total_requests: int
    confirmed_count: int
    predictive_count: int
    completed_count: int
    provisional_count: int
    failed_count: int
    deterministic_count: int
    llm_assisted_count: int
    rejected_hypotheses_count: int
    avg_analysis_latency_ms: float | None = None
    p95_analysis_latency_ms: float | None = None
    ollama_available: bool = False
    queue_depth: int = 0
    pending_events: int = 0
