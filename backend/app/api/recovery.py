"""Human-Approved Recovery Planning & Approval API routes (Task 1.6.1).

Planning and approval ONLY — no remediation actions are executed.
All business logic lives in app.services.recovery.recovery_service.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_database_session, get_development_reviewer
from app.schemas.recovery_schemas import (
    ProposalApproveRequest,
    ProposalCancelRequest,
    ProposalRejectRequest,
    RecoveryHealthResponse,
    RecoveryOverviewResponse,
    RecoveryProposalCreateRequest,
    RecoveryProposalDetailResponse,
    RecoveryProposalListResponse,
    RecoveryProposalResponse,
)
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
    reviewer_id: str = Depends(get_development_reviewer),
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
        actor=reviewer_id,
        preferred_strategy_id=payload.preferred_strategy_id,
        ttl_minutes=payload.ttl_minutes,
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
    reviewer_id: str = Depends(get_development_reviewer),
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
        reviewer_id=reviewer_id,
        decision_reason=payload.decision_reason,
        db=db,
    )


@router.post(
    "/proposals/{proposal_id}/reject",
    response_model=RecoveryProposalResponse,
    summary="Reject a pending recovery proposal",
)
async def reject_recovery_proposal(
    proposal_id: uuid.UUID,
    payload: ProposalRejectRequest,
    reviewer_id: str = Depends(get_development_reviewer),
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
        reviewer_id=reviewer_id,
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
    reviewer_id: str = Depends(get_development_reviewer),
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
        reviewer_id=reviewer_id,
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
