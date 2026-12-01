"""Human-Approved Recovery Planning & Approval API routes (Task 1.6.1).

Planning and approval ONLY — no remediation actions are executed.
All business logic lives in app.services.recovery.recovery_service.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_database_session, require_permission
from app.core.rbac import Permission
from app.db.models.user import User
from app.schemas.recovery_schemas import (
    AuditLogListResponse,
    DryRunPlanResponse,
    DryRunRequest,
    ExecuteProposalRequest,
    ProposalApproveRequest,
    ProposalCancelRequest,
    ProposalRejectRequest,
    ReconciliationResponse,
    RecoveryActionDetailResponse,
    RecoveryActionExecutionResponse,
    RecoveryActionListResponse,
    RecoveryExecutionHealthResponse,
    RecoveryHealthResponse,
    RecoveryOverviewResponse,
    RecoveryProposalCreateRequest,
    RecoveryProposalDetailResponse,
    RecoveryProposalListResponse,
    RecoveryProposalResponse,
    RollbackApprovalResponse,
    RollbackExecutionRequest,
    SimulatorMutationListResponse,
)
from app.services.recovery.execution_service import RecoveryExecutionService
from app.services.recovery.recovery_service import RecoveryProposalService

router = APIRouter(prefix="/recovery", tags=["Recovery"])


@router.post(
    "/proposals",
    response_model=RecoveryProposalResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Generate a human-approved recovery proposal from an RCA report",
)
async def create_recovery_proposal(
    payload: RecoveryProposalCreateRequest,
    current_user: User = Depends(require_permission(Permission.RECOVERY_PROPOSALS_CREATE)),
    db: AsyncSession | None = Depends(get_database_session),
) -> RecoveryProposalResponse:
    """Create a deterministic, risk-evaluated recovery proposal (planning only)."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    return await RecoveryProposalService.create_proposal(
        rca_report_id=payload.rca_report_id,
        db=db,
        actor=current_user.email,
        preferred_strategy_id=payload.preferred_strategy_id,
        ttl_minutes=payload.ttl_minutes,
        created_by_user_id=current_user.user_id,
    )


@router.get(
    "/proposals",
    response_model=RecoveryProposalListResponse,
    summary="List recovery proposals with pagination and filters",
)
async def list_recovery_proposals(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    execution_id: uuid.UUID | None = Query(default=None),
    rca_report_id: uuid.UUID | None = Query(default=None),
    proposal_status: str | None = Query(default=None),
    risk_level: str | None = Query(default=None),
    _user: User = Depends(require_permission(Permission.EXECUTIONS_READ)),
    db: AsyncSession | None = Depends(get_database_session),
) -> RecoveryProposalListResponse:
    """Return paginated recovery proposals filtered by execution, RCA, status, or risk."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    return await RecoveryProposalService.list_proposals(
        db=db,
        skip=skip,
        limit=limit,
        execution_id=execution_id,
        rca_report_id=rca_report_id,
        proposal_status=proposal_status,
        risk_level=risk_level,
    )


@router.get(
    "/proposals/{proposal_id}",
    response_model=RecoveryProposalDetailResponse,
    summary="Get recovery proposal details and audit history",
)
async def get_recovery_proposal_detail(
    proposal_id: uuid.UUID,
    _user: User = Depends(require_permission(Permission.EXECUTIONS_READ)),
    db: AsyncSession | None = Depends(get_database_session),
) -> RecoveryProposalDetailResponse:
    """Return a recovery proposal with its immutable audit trail."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    detail = await RecoveryProposalService.get_proposal_detail(proposal_id, db)
    if detail is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Recovery proposal not found",
        )
    return detail


@router.post(
    "/proposals/{proposal_id}/approve",
    response_model=RecoveryProposalResponse,
    summary="Approve a pending recovery proposal (approval record only)",
)
async def approve_recovery_proposal(
    proposal_id: uuid.UUID,
    payload: ProposalApproveRequest,
    current_user: User = Depends(require_permission(Permission.RECOVERY_PROPOSALS_APPROVE)),
    db: AsyncSession | None = Depends(get_database_session),
) -> RecoveryProposalResponse:
    """Record human approval for a pending proposal (does not execute remediation)."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    return await RecoveryProposalService.approve_proposal(
        proposal_id=proposal_id,
        proposal_version=payload.proposal_version,
        reviewer_id=current_user.email,
        decision_reason=payload.decision_reason,
        db=db,
        approver_user_id=current_user.user_id,
    )


@router.post(
    "/proposals/{proposal_id}/reject",
    response_model=RecoveryProposalResponse,
    summary="Reject a pending recovery proposal",
)
async def reject_recovery_proposal(
    proposal_id: uuid.UUID,
    payload: ProposalRejectRequest,
    current_user: User = Depends(require_permission(Permission.RECOVERY_PROPOSALS_REJECT)),
    db: AsyncSession | None = Depends(get_database_session),
) -> RecoveryProposalResponse:
    """Reject a pending recovery proposal with a mandatory reason."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    return await RecoveryProposalService.reject_proposal(
        proposal_id=proposal_id,
        proposal_version=payload.proposal_version,
        reviewer_id=current_user.email,
        decision_reason=payload.decision_reason,
        db=db,
    )


@router.post(
    "/proposals/{proposal_id}/cancel",
    response_model=RecoveryProposalResponse,
    summary="Cancel a pending recovery proposal",
)
async def cancel_recovery_proposal(
    proposal_id: uuid.UUID,
    payload: ProposalCancelRequest,
    current_user: User = Depends(require_permission(Permission.RECOVERY_PROPOSALS_REJECT)),
    db: AsyncSession | None = Depends(get_database_session),
) -> RecoveryProposalResponse:
    """Cancel a pending recovery proposal."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    return await RecoveryProposalService.cancel_proposal(
        proposal_id=proposal_id,
        proposal_version=payload.proposal_version,
        reviewer_id=current_user.email,
        decision_reason=payload.decision_reason,
        db=db,
    )


@router.get(
    "/overview",
    response_model=RecoveryOverviewResponse,
    summary="Recovery planning metrics",
)
async def get_recovery_overview(
    db: AsyncSession | None = Depends(get_database_session),
) -> RecoveryOverviewResponse:
    """Return aggregated recovery proposal counts by status and risk level."""
    return await RecoveryProposalService.get_overview(db)


@router.get(
    "/health",
    response_model=RecoveryHealthResponse,
    summary="Recovery planning service health",
)
async def get_recovery_health() -> RecoveryHealthResponse:
    """Return recovery planning availability (autonomous execution disabled)."""
    return RecoveryHealthResponse(
        planning_enabled=True,
        autonomous_execution_enabled=False,
        strategy_count=RecoveryProposalService.strategy_count(),
    )


@router.post(
    "/proposals/{proposal_id}/dry-run",
    response_model=DryRunPlanResponse,
    summary="Validate and return a dry-run recovery plan without executing",
)
async def dry_run_recovery_proposal(
    proposal_id: uuid.UUID,
    payload: DryRunRequest | None = None,
    current_user: User = Depends(require_permission(Permission.RECOVERY_EXECUTE)),
    db: AsyncSession | None = Depends(get_database_session),
) -> DryRunPlanResponse:
    """Validate proposal eligibility and preconditions with zero state mutations."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    return await RecoveryExecutionService.dry_run_proposal(
        proposal_id=proposal_id,
        reviewer_id=current_user.email,
        db=db,
        context=payload.context if payload else None,
    )


@router.post(
    "/proposals/{proposal_id}/execute",
    response_model=RecoveryActionExecutionResponse,
    summary="Execute an approved recovery proposal in the simulator sandbox",
)
async def execute_recovery_proposal(
    proposal_id: uuid.UUID,
    payload: ExecuteProposalRequest | None = None,
    current_user: User = Depends(require_permission(Permission.RECOVERY_EXECUTE)),
    db: AsyncSession | None = Depends(get_database_session),
) -> RecoveryActionExecutionResponse:
    """Execute an approved proposal via registered simulator adapters (kill-switch gated)."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    return await RecoveryExecutionService.execute_proposal(
        proposal_id=proposal_id,
        reviewer_id=current_user.email,
        db=db,
        idempotency_key=payload.idempotency_key if payload else None,
        context=payload.context if payload else None,
    )


@router.get(
    "/executions",
    response_model=RecoveryActionListResponse,
    summary="List sandboxed recovery executions",
)
async def list_recovery_executions(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    proposal_id: uuid.UUID | None = Query(default=None),
    execution_id: uuid.UUID | None = Query(default=None),
    action_status: str | None = Query(default=None),
    _user: User = Depends(require_permission(Permission.EXECUTIONS_READ)),
    db: AsyncSession | None = Depends(get_database_session),
) -> RecoveryActionListResponse:
    """Return paginated recovery execution records."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    return await RecoveryExecutionService.list_executions(
        db=db,
        skip=skip,
        limit=limit,
        proposal_id=proposal_id,
        execution_id=execution_id,
        action_status=action_status,
    )


@router.get(
    "/executions/{recovery_action_id}",
    response_model=RecoveryActionDetailResponse,
    summary="Get recovery execution details, verification, and audit history",
)
async def get_recovery_execution_detail(
    recovery_action_id: uuid.UUID,
    _user: User = Depends(require_permission(Permission.EXECUTIONS_READ)),
    db: AsyncSession | None = Depends(get_database_session),
) -> RecoveryActionDetailResponse:
    """Retrieve a single sandboxed recovery action and its audit trail."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    detail = await RecoveryExecutionService.get_execution_detail(recovery_action_id, db)
    if detail is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Recovery execution not found",
        )
    return detail


@router.post(
    "/executions/{recovery_action_id}/cancel",
    response_model=RecoveryActionExecutionResponse,
    summary="Cancel a queued or running recovery execution",
)
async def cancel_recovery_execution(
    recovery_action_id: uuid.UUID,
    current_user: User = Depends(require_permission(Permission.RECOVERY_EXECUTE)),
    db: AsyncSession | None = Depends(get_database_session),
) -> RecoveryActionExecutionResponse:
    """Cancel an active recovery execution safely."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    return await RecoveryExecutionService.cancel_execution(
        action_id=recovery_action_id,
        reviewer_id=current_user.email,
        db=db,
    )


@router.post(
    "/executions/{recovery_action_id}/approve-rollback",
    response_model=RollbackApprovalResponse,
    summary="Explicitly approve rollback for a succeeded reversible recovery action",
)
async def approve_recovery_rollback(
    recovery_action_id: uuid.UUID,
    payload: RollbackExecutionRequest | None = None,
    current_user: User = Depends(require_permission(Permission.RECOVERY_ROLLBACK)),
    db: AsyncSession | None = Depends(get_database_session),
) -> RollbackApprovalResponse:
    """Create a distinct immutable rollback approval record."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    return await RecoveryExecutionService.approve_rollback(
        action_id=recovery_action_id,
        reviewer_id=current_user.email,
        decision_reason=payload.reason if payload else None,
        db=db,
    )


@router.post(
    "/executions/{recovery_action_id}/rollback",
    response_model=RecoveryActionExecutionResponse,
    summary="Roll back a reversible sandboxed recovery action (requires rollback approval)",
)
async def rollback_recovery_execution(
    recovery_action_id: uuid.UUID,
    payload: RollbackExecutionRequest | None = None,
    current_user: User = Depends(require_permission(Permission.RECOVERY_ROLLBACK)),
    db: AsyncSession | None = Depends(get_database_session),
) -> RecoveryActionExecutionResponse:
    """Restore original simulator state for reversible actions and verify restoration."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    return await RecoveryExecutionService.rollback_execution(
        action_id=recovery_action_id,
        reviewer_id=current_user.email,
        reason=payload.reason if payload else None,
        db=db,
    )


@router.post(
    "/executions/{recovery_action_id}/reconcile",
    response_model=ReconciliationResponse,
    summary="Reconcile an interrupted or inconsistent recovery action",
)
async def reconcile_recovery_execution(
    recovery_action_id: uuid.UUID,
    current_user: User = Depends(require_permission(Permission.RECOVERY_RECONCILE)),
    db: AsyncSession | None = Depends(get_database_session),
) -> ReconciliationResponse:
    """Reconcile recovery action against persistent SimulatorState."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    return await RecoveryExecutionService.reconcile_action(
        action_id=recovery_action_id,
        actor=current_user.email,
        db=db,
    )


@router.get(
    "/execution/health",
    response_model=RecoveryExecutionHealthResponse,
    summary="Recovery execution subsystem health and kill-switch status",
)
async def get_recovery_execution_health(
    db: AsyncSession | None = Depends(get_database_session),
) -> RecoveryExecutionHealthResponse:
    """Return kill switch state, registered adapters, and active execution count."""
    return await RecoveryExecutionService.get_execution_health(db)


@router.get(
    "/mutations",
    response_model=SimulatorMutationListResponse,
    summary="List durable simulator mutation ledger entries",
)
async def list_simulator_mutations(
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    recovery_action_id: uuid.UUID | None = Query(None),
    execution_id: uuid.UUID | None = Query(None),
    mutation_status: str | None = Query(None),
    _user: User = Depends(require_permission(Permission.LEDGER_READ)),
    db: AsyncSession | None = Depends(get_database_session),
) -> SimulatorMutationListResponse:
    """List durable simulator mutation ledger summaries."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    return await RecoveryExecutionService.list_mutations(
        db=db,
        skip=skip,
        limit=limit,
        recovery_action_id=recovery_action_id,
        execution_id=execution_id,
        mutation_status=mutation_status,
    )


@router.get(
    "/audit-logs",
    response_model=AuditLogListResponse,
    summary="List read-only recovery and platform audit logs",
)
async def list_audit_logs(
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    actor: str | None = Query(None),
    action: str | None = Query(None),
    entity_type: str | None = Query(None),
    _user: User = Depends(require_permission(Permission.AUDIT_READ)),
    db: AsyncSession | None = Depends(get_database_session),
) -> AuditLogListResponse:
    """List read-only audit events with optional filtering."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    return await RecoveryExecutionService.list_audit_logs(
        db=db,
        skip=skip,
        limit=limit,
        actor=actor,
        action=action,
        entity_type=entity_type,
    )
