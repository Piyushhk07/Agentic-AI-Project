"""Root Cause Analysis (RCA) API routes (Task 1.5.1 — Read-Only).

All business logic lives in app.services.rca. Route handlers are thin wrappers
complying with AGENTS.md Architecture Rule #1 & #2.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.dependencies import get_database_session, require_permission
from app.core.rbac import Permission
from app.db.models.user import User
from app.schemas.rca_schemas import (
    RcaEnqueueResponse,
    RcaHealthResponse,
    RcaListResponse,
    RcaReportResponse,
)
from app.services.rca.llm_client import OllamaRcaClient
from app.services.rca.rca_service import RcaService, SimilarFailureRetriever

router = APIRouter(prefix="/rca", tags=["RCA"])


async def _get_rca_queue_stats(request: Request) -> tuple[int, int, bool]:
    worker = getattr(request.app.state, "rca_worker", None)
    if worker is None:
        return 0, 0, False
    q_depth, pending = await worker.get_queue_stats()
    return q_depth, pending, bool(worker.is_running)


@router.post(
    "/executions/{execution_id}",
    response_model=RcaEnqueueResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Request confirmed RCA for an eligible terminal execution",
)
async def request_confirmed_rca(
    execution_id: uuid.UUID,
    _user: User = Depends(require_permission(Permission.RCA_TRIGGER)),
    db: AsyncSession | None = Depends(get_database_session),
) -> RcaEnqueueResponse:
    """Run or return idempotent confirmed RCA for a terminal execution."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    ex = await RcaService.check_confirmed_eligibility(execution_id, db)
    if ex is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Eligible terminal execution not found",
        )
    report = await RcaService.analyze_execution(
        execution_id=execution_id,
        db=db,
        analysis_type="confirmed",
    )
    return RcaEnqueueResponse(
        execution_id=execution_id,
        analysis_type="confirmed",
        rca_status=report.rca_status if report else "failed",  # type: ignore[arg-type]
        report_id=report.report_id if report else None,
        message="Confirmed RCA completed (read-only)",
    )


@router.post(
    "/predictions/{prediction_id}",
    response_model=RcaEnqueueResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Request predictive RCA for an alerted shadow prediction",
)
async def request_predictive_rca(
    prediction_id: uuid.UUID,
    _user: User = Depends(require_permission(Permission.RCA_TRIGGER)),
    db: AsyncSession | None = Depends(get_database_session),
) -> RcaEnqueueResponse:
    """Run provisional predictive RCA using strictly checkpoint-time evidence."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    pred = await RcaService.check_predictive_eligibility(prediction_id, db)
    if pred is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Eligible alerted shadow prediction not found",
        )
    report = await RcaService.analyze_execution(
        execution_id=pred.execution_id,
        db=db,
        analysis_type="predictive",
        prediction_id=pred.prediction_id,
        checkpoint_policy=pred.checkpoint_policy,
        cutoff_time=pred.checkpoint_timestamp,
    )
    return RcaEnqueueResponse(
        execution_id=pred.execution_id,
        analysis_type="predictive",
        rca_status=report.rca_status if report else "failed",  # type: ignore[arg-type]
        report_id=report.report_id if report else None,
        message="Provisional predictive RCA completed (read-only)",
    )


@router.get(
    "/health",
    response_model=RcaHealthResponse,
    summary="RCA worker, Ollama LLM, and pgvector availability",
)
async def get_rca_health(request: Request) -> RcaHealthResponse:
    """Return availability of RCA pipeline, local Ollama LLM, and Redis queue."""
    ollama_ok = await OllamaRcaClient.check_health()
    q_depth, pending, running = await _get_rca_queue_stats(request)
    try:
        import pgvector  # noqa: F401

        pgvec_ok = True
    except ImportError:
        pgvec_ok = False

    return RcaHealthResponse(
        rca_enabled=settings.rca_enabled,
        ollama_available=ollama_ok,
        ollama_model=settings.ollama_rca_model,
        ollama_base_url=settings.ollama_base_url,
        pgvector_available=pgvec_ok,
        embedding_model_loaded=SimilarFailureRetriever.is_embedding_model_loaded(),
        queue_depth=q_depth,
        pending_events=pending,
        worker_running=running,
    )


@router.get(
    "",
    response_model=RcaListResponse,
    summary="List RCA reports with pagination and filters",
)
async def list_rca_reports(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    execution_id: uuid.UUID | None = Query(default=None),
    analysis_type: str | None = Query(default=None),
    rca_status: str | None = Query(default=None),
    failure_type: str | None = Query(default=None),
    db: AsyncSession | None = Depends(get_database_session),
) -> RcaListResponse:
    """Return paginated RCA reports filtered by execution, type, status, or category."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    return await RcaService.list_reports(
        db=db,
        skip=skip,
        limit=limit,
        execution_id=execution_id,
        analysis_type=analysis_type,
        rca_status=rca_status,
        failure_type=failure_type,
    )


@router.get(
    "/executions/{execution_id}",
    response_model=list[RcaReportResponse],
    summary="Get RCA reports for an execution",
)
async def get_rca_for_execution(
    execution_id: uuid.UUID,
    db: AsyncSession | None = Depends(get_database_session),
) -> list[RcaReportResponse]:
    """Return confirmed and/or predictive RCA reports for an execution."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    return await RcaService.get_reports_for_execution(execution_id, db)


@router.get(
    "/{rca_id}",
    response_model=RcaReportResponse,
    summary="Get detailed RCA report by ID",
)
async def get_rca_report(
    rca_id: uuid.UUID,
    db: AsyncSession | None = Depends(get_database_session),
) -> RcaReportResponse:
    """Retrieve a single detailed RCA report by its UUID."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    report = await RcaService.get_report_by_id(rca_id, db)
    if report is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="RCA report not found",
        )
    return report
