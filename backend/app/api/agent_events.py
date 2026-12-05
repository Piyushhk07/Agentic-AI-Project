"""Authenticated framework-neutral agent event ingestion API."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.dependencies import get_database_session
from app.schemas.agent_schemas import (
    AgentEventBatchIngestRequest,
    AgentEventBatchIngestResponse,
)
from app.services.agents.agent_auth_service import AgentAuthService
from app.services.agents.agent_ingestion_service import AgentEventIngestionService

router = APIRouter(tags=["Agent Ingestion"])


async def _enforce_payload_size(request: Request) -> None:
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) > settings.agent_ingest_max_payload_bytes:
                raise HTTPException(
                    status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                    detail="Agent event payload exceeds maximum allowed size",
                )
        except ValueError:
            pass
    body = await request.body()
    if len(body) > settings.agent_ingest_max_payload_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="Agent event payload exceeds maximum allowed size",
        )


@router.post(
    "/agent-events",
    response_model=AgentEventBatchIngestResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Ingest authenticated framework-neutral agent events",
    dependencies=[Depends(_enforce_payload_size)],
)
async def ingest_agent_events(
    payload: AgentEventBatchIngestRequest,
    x_agent_key: str | None = Header(default=None, alias="X-Agent-Key"),
    db: AsyncSession | None = Depends(get_database_session),
) -> AgentEventBatchIngestResponse:
    """Authenticate an agent credential, enforce limits, and idempotently persist events."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    credential = await AgentAuthService.authenticate_agent_key(x_agent_key, db)
    await AgentAuthService.enforce_ingest_rate_limit(credential.agent_id)
    return await AgentEventIngestionService.ingest_batch(payload, credential, db)

