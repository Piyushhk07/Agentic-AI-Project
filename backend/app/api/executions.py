"""Agent execution lifecycle and simulation API routes.

Complies strictly with AGENTS.md Architecture Rule #1 & #2 (No business logic
or direct DB access in route handlers; handlers delegate to services).
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import (
    get_agent_service,
    get_database_session,
    get_stream_producer,
    get_telemetry_ingestion_service,
    require_permission,
)
from app.core.rbac import Permission
from app.db.models.user import User
from app.schemas.execution_schemas import (
    ExecutionDetailResponse,
    ExecutionResponse,
    ExecutionStepResponse,
    SimulateBatchRequest,
    SimulateExecutionRequest,
    SimulateExecutionResponse,
)
from app.schemas.telemetry_schemas import TelemetryEventResponse
from app.services.agents.agent_service import AgentService
from app.services.telemetry.ingestion_service import TelemetryIngestionService
from app.services.telemetry.stream_producer import StreamProducer

router = APIRouter(prefix="/executions", tags=["Executions"])


@router.post(
    "/simulate",
    response_model=SimulateExecutionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Simulate a single agent execution",
)
async def simulate_execution(
    payload: SimulateExecutionRequest,
    _user: User = Depends(require_permission(Permission.EXECUTIONS_SIMULATE)),
    db: AsyncSession | None = Depends(get_database_session),
    agent_service: AgentService = Depends(get_agent_service),
    producer: StreamProducer = Depends(get_stream_producer),
) -> SimulateExecutionResponse:
    """Execute a configurable synthetic agent run and stream telemetry to Redis."""
    return await agent_service.run_simulation(payload, db=db, producer=producer)


@router.post(
    "/simulate/batch",
    response_model=list[SimulateExecutionResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Simulate a batch of agent executions",
)
async def simulate_batch_executions(
    payload: SimulateBatchRequest,
    _user: User = Depends(require_permission(Permission.EXECUTIONS_SIMULATE)),
    db: AsyncSession | None = Depends(get_database_session),
    agent_service: AgentService = Depends(get_agent_service),
    producer: StreamProducer = Depends(get_stream_producer),
) -> list[SimulateExecutionResponse]:
    """Execute a batch of synthetic agent runs across varied failure scenarios."""
    return await agent_service.run_batch_simulation(payload, db=db, producer=producer)


@router.get(
    "",
    response_model=list[ExecutionResponse],
    summary="List recent executions",
)
async def list_executions(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: AsyncSession | None = Depends(get_database_session),
    agent_service: AgentService = Depends(get_agent_service),
) -> list[ExecutionResponse]:
    """Retrieve paginated execution runs."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    return await agent_service.list_executions_response(db, skip=skip, limit=limit)


@router.get(
    "/{execution_id}",
    response_model=ExecutionDetailResponse,
    summary="Get execution details with steps and tool calls",
)
async def get_execution_detail(
    execution_id: uuid.UUID,
    db: AsyncSession | None = Depends(get_database_session),
    agent_service: AgentService = Depends(get_agent_service),
) -> ExecutionDetailResponse:
    """Retrieve execution trace by UUID including all execution steps and tool invocations."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    detail = await agent_service.get_execution_detail(execution_id, db)
    if detail is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Execution with ID '{execution_id}' not found",
        )
    return detail


@router.get(
    "/{execution_id}/steps",
    response_model=list[ExecutionStepResponse],
    summary="Get steps for an execution",
)
async def get_execution_steps(
    execution_id: uuid.UUID,
    db: AsyncSession | None = Depends(get_database_session),
    agent_service: AgentService = Depends(get_agent_service),
) -> list[ExecutionStepResponse]:
    """Retrieve ordered execution steps for a specific execution."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    execution = await agent_service.get_execution(execution_id, db)
    if execution is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Execution with ID '{execution_id}' not found",
        )
    return await agent_service.get_execution_steps_response(execution_id, db)


@router.get(
    "/{execution_id}/telemetry",
    response_model=list[TelemetryEventResponse],
    summary="Get telemetry events for an execution",
)
async def get_execution_telemetry(
    execution_id: uuid.UUID,
    db: AsyncSession | None = Depends(get_database_session),
    agent_service: AgentService = Depends(get_agent_service),
    ingestion_service: TelemetryIngestionService = Depends(get_telemetry_ingestion_service),
) -> list[TelemetryEventResponse]:
    """Retrieve all chronological telemetry events for a specific execution."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    execution = await agent_service.get_execution(execution_id, db)
    if execution is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Execution with ID '{execution_id}' not found",
        )
    events = await ingestion_service.get_events_by_execution(execution_id, db)
    return [TelemetryEventResponse.model_validate(e) for e in events]
