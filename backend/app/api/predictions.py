"""Read-only Shadow-Mode Failure Prediction API routes.

Complies with AGENTS.md Architecture Rule #1 & #2 (no business logic or direct DB
access in route handlers) and Task 1.4.4.3 read-only shadow constraints.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_database_session
from app.schemas.shadow_prediction_schemas import (
    ShadowPredictionHealthResponse,
    ShadowPredictionListResponse,
    ShadowPredictionOverviewResponse,
    ShadowPredictionResponse,
)
from app.services.prediction.shadow_prediction_service import ShadowPredictionService

router = APIRouter(prefix="/predictions", tags=["Predictions"])


async def _get_queue_stats_from_app(request: Request) -> tuple[int, int, bool]:
    worker = getattr(request.app.state, "shadow_worker", None)
    if worker is None:
        return 0, 0, False
    q_depth, pending = await worker.get_queue_stats()
    return q_depth, pending, bool(worker.is_running)


@router.get(
    "/shadow/overview",
    response_model=ShadowPredictionOverviewResponse,
    summary="Shadow-mode prediction overview metrics (read-only)",
)
async def get_shadow_overview(
    request: Request,
    db: AsyncSession | None = Depends(get_database_session),
) -> ShadowPredictionOverviewResponse:
    """Return aggregated shadow-mode prediction counts, alerts, and latencies."""
    q_depth, pending, _ = await _get_queue_stats_from_app(request)
    return await ShadowPredictionService.get_overview(
        db=db,
        queue_depth=q_depth,
        pending_events=pending,
    )


@router.get(
    "/shadow/health",
    response_model=ShadowPredictionHealthResponse,
    summary="Shadow-mode model availability and worker health",
)
async def get_shadow_health(request: Request) -> ShadowPredictionHealthResponse:
    """Return shadow model availability, version, schema, and queue health."""
    q_depth, pending, running = await _get_queue_stats_from_app(request)
    return await ShadowPredictionService.get_health(
        queue_depth=q_depth,
        pending_events=pending,
        worker_running=running,
    )


@router.get(
    "/shadow",
    response_model=ShadowPredictionListResponse,
    summary="List shadow-mode checkpoint predictions",
)
async def list_shadow_predictions(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    execution_id: uuid.UUID | None = Query(default=None),
    agent_id: uuid.UUID | None = Query(default=None),
    checkpoint_policy: str | None = Query(default=None),
    alert_decision: bool | None = Query(default=None),
    model_version: str | None = Query(default=None),
    start_time: datetime | None = Query(default=None),
    end_time: datetime | None = Query(default=None),
    db: AsyncSession | None = Depends(get_database_session),
) -> ShadowPredictionListResponse:
    """Return paginated and filtered read-only shadow predictions."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    return await ShadowPredictionService.list_predictions(
        db=db,
        skip=skip,
        limit=limit,
        execution_id=execution_id,
        agent_id=agent_id,
        checkpoint_policy=checkpoint_policy,
        alert_decision=alert_decision,
        model_version=model_version,
        start_time=start_time,
        end_time=end_time,
    )


@router.get(
    "/shadow/executions/{execution_id}",
    response_model=list[ShadowPredictionResponse],
    summary="Get shadow predictions for an execution",
)
async def get_shadow_predictions_for_execution(
    execution_id: uuid.UUID,
    db: AsyncSession | None = Depends(get_database_session),
) -> list[ShadowPredictionResponse]:
    """Return all shadow checkpoint predictions for a given execution UUID."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    return await ShadowPredictionService.get_predictions_for_execution(execution_id, db)


@router.get(
    "/shadow/{prediction_id}",
    response_model=ShadowPredictionResponse,
    summary="Get a single shadow prediction by ID",
)
async def get_shadow_prediction_by_id(
    prediction_id: uuid.UUID,
    db: AsyncSession | None = Depends(get_database_session),
) -> ShadowPredictionResponse:
    """Return a single read-only shadow prediction by its UUID."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    item = await ShadowPredictionService.get_prediction_by_id(prediction_id, db)
    if item is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Shadow prediction not found",
        )
    return item
