"""Recovery action and human-approved recovery proposal schemas (Task 1.6.1)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

RiskLevelType = Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]
ProposalStatusType = Literal[
    "proposed",
    "pending_approval",
    "approved",
    "rejected",
    "cancelled",
    "expired",
    "superseded",
    "blocked",
]


class RecoveryActionResponse(BaseModel):
    """Schema representing an autonomous recovery attempt (future Task 1.6.2)."""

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


class RecoveryProposalCreateRequest(BaseModel):
    """Request to generate a human-approved recovery proposal from an RCA report."""

    model_config = ConfigDict(extra="forbid")

    rca_report_id: uuid.UUID = Field(..., description="Eligible RCA report UUID")
    preferred_strategy_id: str | None = Field(
        default=None, description="Optional strategy hint (validated against catalogue)"
    )
    ttl_minutes: int = Field(
        default=1440, ge=5, le=10080, description="Proposal expiration window in minutes"
    )


class ProposalApproveRequest(BaseModel):
    """Request to approve a pending recovery proposal (planning record only)."""

    model_config = ConfigDict(extra="forbid")

    proposal_version: int = Field(..., ge=1, description="Exact proposal version being approved")
    decision_reason: str | None = Field(default=None, max_length=1000)


class ProposalRejectRequest(BaseModel):
    """Request to reject a pending recovery proposal with a mandatory reason."""

    model_config = ConfigDict(extra="forbid")

    proposal_version: int = Field(..., ge=1, description="Exact proposal version being rejected")
    decision_reason: str = Field(..., min_length=3, max_length=1000)


class ProposalCancelRequest(BaseModel):
    """Request to cancel a pending recovery proposal."""

    model_config = ConfigDict(extra="forbid")

    proposal_version: int = Field(..., ge=1, description="Exact proposal version being cancelled")
    decision_reason: str | None = Field(default=None, max_length=1000)


class AuditEventResponse(BaseModel):
    """Immutable audit trail entry for a recovery proposal."""

    model_config = ConfigDict(from_attributes=True)

    log_id: uuid.UUID
    entity_type: str
    entity_id: uuid.UUID
    action: str
    actor: str
    details: dict[str, Any]
    created_at: datetime


class RecoveryProposalResponse(BaseModel):
    """Structured recovery proposal response (planning & approval only)."""

    model_config = ConfigDict(from_attributes=True)

    proposal_id: uuid.UUID
    execution_id: uuid.UUID
    rca_report_id: uuid.UUID
    proposal_version: int
    content_hash: str
    strategy_id: str
    failure_category: str
    reason: str
    supporting_evidence_ids: list[str]
    preconditions: list[str]
    expected_benefit: str
    potential_risks: list[str]
    risk_score: float = Field(..., ge=0.0, le=1.0)
    risk_level: RiskLevelType
    approval_requirement: str
    risk_breakdown: dict[str, Any]
    proposal_status: ProposalStatusType
    reviewer_id: str | None = None
    decision_reason: str | None = None
    decided_at: datetime | None = None
    expires_at: datetime | None = None
    superseded_by_proposal_id: uuid.UUID | None = None
    created_at: datetime
    updated_at: datetime
    execution_triggered: bool = Field(
        default=False, description="Always false in Task 1.6.1 (planning only)"
    )
    auth_mode: str = Field(default="development_header_or_jwt")


class RecoveryProposalDetailResponse(RecoveryProposalResponse):
    """Detailed recovery proposal including immutable audit history."""

    audit_history: list[AuditEventResponse] = Field(default_factory=list)


class RecoveryProposalListResponse(BaseModel):
    """Paginated list of recovery proposals."""

    total: int
    skip: int
    limit: int
    items: list[RecoveryProposalResponse]


class RecoveryOverviewResponse(BaseModel):
    """Recovery planning metrics (no execution triggered)."""

    total_proposals: int
    pending_approval_count: int
    approved_count: int
    rejected_count: int
    blocked_count: int
    cancelled_count: int
    expired_count: int
    by_risk_level: dict[str, int]
    executed_actions_count: int = 0


class RecoveryHealthResponse(BaseModel):
    """Recovery planning service health."""

    planning_enabled: bool = True
    autonomous_execution_enabled: bool = False
    auth_mode: str = "development_header_or_jwt"
    strategy_count: int


class DryRunRequest(BaseModel):
    """Optional context for dry-run validation."""

    model_config = ConfigDict(extra="forbid")

    context: dict[str, Any] = Field(default_factory=dict)


class DryRunPlanResponse(BaseModel):
    """Structured dry-run execution plan (zero state mutations)."""

    proposal_id: uuid.UUID
    execution_id: uuid.UUID
    proposal_version: int
    strategy_id: str
    eligible: bool
    strategy_supported: bool
    preconditions_satisfied: bool
    planned_operation: str
    expected_impact: str
    reversible: bool
    execution_enabled: bool
    is_dry_run: bool = True
    validation_errors: list[str] = Field(default_factory=list)


class ExecuteProposalRequest(BaseModel):
    """Request to execute an approved proposal in the simulator sandbox."""

    model_config = ConfigDict(extra="forbid")

    idempotency_key: str | None = Field(default=None, max_length=128)
    context: dict[str, Any] = Field(default_factory=dict)


class RollbackExecutionRequest(BaseModel):
    """Request to roll back a reversible sandboxed recovery action."""

    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=500)


class RecoveryActionExecutionResponse(BaseModel):
    """Sandboxed recovery action execution record."""

    model_config = ConfigDict(from_attributes=True)

    action_id: uuid.UUID
    execution_id: uuid.UUID
    proposal_id: uuid.UUID | None = None
    proposal_version: int | None = None
    approved_content_hash: str | None = None
    approval_id: uuid.UUID | None = None
    idempotency_key: str | None = None
    attempt_number: int
    max_attempts: int
    strategy_type: str
    status: str
    preconditions: dict[str, Any]
    outcome: dict[str, Any] | None = None
    verification_status: str | None = None
    verification_details: dict[str, Any] = Field(default_factory=dict)
    rollback_status: str | None = None
    rollback_details: dict[str, Any] = Field(default_factory=dict)
    pre_state_version: int | None = None
    post_state_version: int | None = None
    cancel_requested: bool = False
    reconciliation_status: str | None = None
    reconciliation_details: dict[str, Any] = Field(default_factory=dict)
    is_dry_run: bool = False
    started_at: datetime
    completed_at: datetime | None = None
    approved_by: str | None = None


class RollbackApprovalResponse(BaseModel):
    """Immutable rollback approval record."""

    model_config = ConfigDict(from_attributes=True)

    approval_id: uuid.UUID
    proposal_id: uuid.UUID
    target_action_id: uuid.UUID
    reviewer_id: str
    decision_reason: str | None = None
    is_valid: bool
    approved_at: datetime


class ReconciliationResponse(BaseModel):
    """Result of reconciling an interrupted or inconsistent recovery action."""

    action_id: uuid.UUID
    reconciliation_status: str
    details: dict[str, Any]


class RecoveryActionDetailResponse(RecoveryActionExecutionResponse):
    """Detailed recovery action with audit trail."""

    audit_history: list[AuditEventResponse] = Field(default_factory=list)


class RecoveryActionListResponse(BaseModel):
    """Paginated list of recovery action executions."""

    total: int
    skip: int
    limit: int
    items: list[RecoveryActionExecutionResponse]


class RecoveryExecutionHealthResponse(BaseModel):
    """Recovery execution subsystem health & global kill switch state."""

    execution_enabled: bool
    dry_run_enabled: bool
    autonomous_execution_enabled: bool = False
    persistent_state_healthy: bool = True
    registered_adapters: list[str]
    active_executions: int
    queued_executions: int = 0
    interrupted_executions: int = 0
    timed_out_executions: int = 0
    reconciliation_backlog: int = 0
    total_retries: int = 0
    total_mutations: int = 0
    committed_mutations: int = 0
    failed_mutations: int = 0
    reversed_mutations: int = 0
    unknown_outcome_mutations: int = 0
    duplicate_mutation_attempts: int = 0
    mutations_awaiting_verification: int = 0
    rollback_conflicts: int = 0
    successful_workflows: int = 0
    failed_workflows: int = 0
    verification_failures: int = 0
    mutation_ledger_healthy: bool = True
    worker_healthy: bool
    auth_mode: str = "development_header_or_jwt"


class SimulatorMutationSummaryResponse(BaseModel):
    """Durable simulator mutation ledger summary (without full state snapshots)."""

    model_config = ConfigDict(from_attributes=True)

    mutation_id: uuid.UUID
    recovery_action_id: uuid.UUID
    attempt_id: uuid.UUID
    proposal_id: uuid.UUID
    proposal_version: int
    simulator_execution_id: uuid.UUID
    mutation_type: str
    target_resource: str
    pre_state_version: int
    post_state_version: int
    mutation_status: str
    reversed_by_mutation_id: uuid.UUID | None = None
    error_message: str | None = None
    created_at: datetime
    committed_at: datetime | None = None
    reversed_at: datetime | None = None


class SimulatorMutationListResponse(BaseModel):
    """Paginated list of durable simulator mutations."""

    total: int
    skip: int
    limit: int
    items: list[SimulatorMutationSummaryResponse]


class AuditLogListResponse(BaseModel):
    """Paginated list of read-only audit events."""

    total: int
    skip: int
    limit: int
    items: list[AuditEventResponse]
