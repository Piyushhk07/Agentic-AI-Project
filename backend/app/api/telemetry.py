"""Telemetry collection and stream pipeline API routes.

Complies with AGENTS.md Architecture Rule #1 & #2 (All logic delegates to services).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import (
    get_database_session,
    get_stream_consumer,
    get_stream_producer,
    get_telemetry_ingestion_service,
)
from app.schemas.telemetry_schemas import (
    PipelineStatusResponse,
    TelemetryEventCreate,
    TelemetryEventResponse,
)
from app.services.telemetry.ingestion_service import TelemetryIngestionService
from app.services.telemetry.stream_consumer import StreamConsumer
from app.services.telemetry.stream_producer import StreamProducer

router = APIRouter(prefix="/telemetry", tags=["Telemetry"])


@router.get(
    "/pipeline/status",
    response_model=PipelineStatusResponse,
    summary="Get telemetry pipeline diagnostics and queue metrics",
)
async def get_pipeline_status(
    db: AsyncSession | None = Depends(get_database_session),
    consumer: StreamConsumer = Depends(get_stream_consumer),
) -> PipelineStatusResponse:
    """Inspect Redis Streams buffer length, consumer group lag, and total DB event counts."""
    return await consumer.get_pipeline_status(db=db)


@router.post(
    "/pipeline/consume",
    summary="Trigger manual consumption of buffered stream messages",
)
async def consume_stream_batch(
    count: int = Query(default=50, ge=1, le=500),
    block_ms: int = Query(default=1000, ge=0, le=10000),
    db: AsyncSession | None = Depends(get_database_session),
    consumer: StreamConsumer = Depends(get_stream_consumer),
) -> dict[str, int]:
    """Read unacknowledged messages from Redis Streams, persist to PostgreSQL, and XACK."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    processed = await consumer.consume_batch(db=db, count=count, block_ms=block_ms)
    return {"messages_processed": processed}


@router.post(
    "/pipeline/recover",
    summary="Trigger recovery of orphaned pending messages",
)
async def recover_pending_stream_messages(
    min_idle_ms: int = Query(default=30000, ge=1000),
    count: int = Query(default=50, ge=1, le=500),
    db: AsyncSession | None = Depends(get_database_session),
    consumer: StreamConsumer = Depends(get_stream_consumer),
) -> dict[str, int]:
    """Claim and process orphaned pending messages from Redis Streams."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    recovered = await consumer.recover_pending_messages(db=db, min_idle_ms=min_idle_ms, count=count)
    return {"messages_recovered": recovered}


@router.post(
    "/events",
    response_model=TelemetryEventResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Ingest a single telemetry event directly",
)
async def ingest_telemetry_event(
    event: TelemetryEventCreate,
    publish_to_stream: bool = Query(default=True),
    db: AsyncSession | None = Depends(get_database_session),
    producer: StreamProducer = Depends(get_stream_producer),
    ingestion_service: TelemetryIngestionService = Depends(get_telemetry_ingestion_service),
) -> TelemetryEventResponse:
    """Ingest a client telemetry event into Redis Streams buffer and/or PostgreSQL."""
    if publish_to_stream:
        await producer.publish_event(event)

    if db is not None:
        await ingestion_service.persist_events_batch([event], db)

    return TelemetryEventResponse(
        event_id=event.event_id or uuid.uuid4(),
        execution_id=event.execution_id,
        event_type=event.event_type,
        payload=event.payload,
        severity=event.severity,
        created_at=event.created_at or datetime.now(UTC),
    )


@router.get(
    "/events/{execution_id}",
    response_model=list[TelemetryEventResponse],
    summary="Query telemetry events for an execution",
)
async def query_execution_events(
    execution_id: uuid.UUID,
    limit: int = Query(default=500, ge=1, le=2000),
    db: AsyncSession | None = Depends(get_database_session),
    ingestion_service: TelemetryIngestionService = Depends(get_telemetry_ingestion_service),
) -> list[TelemetryEventResponse]:
    """Query chronological telemetry event series for an execution."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    events = await ingestion_service.get_events_by_execution(execution_id, db, limit=limit)
    return [TelemetryEventResponse.model_validate(e) for e in events]
