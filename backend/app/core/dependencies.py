"""FastAPI dependency injection factories.

Complies with AGENTS.md Architecture Rule #1 & Rule #2.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import decode_access_token
from app.db.session import get_db
from app.services.agents.agent_service import AgentService
from app.services.observability.health_service import HealthService
from app.services.observability.metrics_service import MetricsService
from app.services.telemetry.ingestion_service import TelemetryIngestionService
from app.services.telemetry.stream_consumer import StreamConsumer
from app.services.telemetry.stream_producer import StreamProducer

__all__ = [
    "get_database_session",
    "get_agent_service",
    "get_stream_producer",
    "get_stream_consumer",
    "get_telemetry_ingestion_service",
    "get_metrics_service",
    "get_health_service",
]


async def get_database_session(
    db: AsyncSession | None = Depends(get_db),
) -> AsyncGenerator[AsyncSession | None, None]:
    """Dependency for providing database session to services."""
    yield db


def get_agent_service() -> AgentService:
    """Dependency provider for AgentService."""
    return AgentService()


def get_stream_producer() -> StreamProducer:
    """Dependency provider for StreamProducer."""
    return StreamProducer()


def get_stream_consumer() -> StreamConsumer:
    """Dependency provider for StreamConsumer."""
    return StreamConsumer()


def get_telemetry_ingestion_service() -> TelemetryIngestionService:
    """Dependency provider for TelemetryIngestionService."""
    return TelemetryIngestionService()


def get_metrics_service() -> MetricsService:
    """Dependency provider for MetricsService."""
    return MetricsService()


def get_health_service() -> HealthService:
    """Dependency provider for HealthService."""
    return HealthService()


def get_development_reviewer(
    authorization: str | None = Header(default=None),
    x_reviewer_id: str | None = Header(default=None),
) -> str:
    """Development-only reviewer identity dependency.

    Accepts either a valid JWT Bearer token (sub/reviewer_id claim) or an
    explicit non-empty X-Reviewer-Id header (rejecting 'anonymous').
    Production user-table authentication is not yet implemented.
    """
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization.split(" ", 1)[1].strip()
        payload = decode_access_token(token)
        if payload and (payload.get("sub") or payload.get("reviewer_id")):
            return str(payload.get("sub") or payload.get("reviewer_id"))
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid bearer token",
        )

    if x_reviewer_id:
        cleaned = x_reviewer_id.strip()
        if cleaned and cleaned.lower() not in ("anonymous", "guest", "unknown"):
            return cleaned
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Unauthorized reviewer identity",
        )

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Reviewer identity required (Bearer JWT or X-Reviewer-Id header)",
    )
