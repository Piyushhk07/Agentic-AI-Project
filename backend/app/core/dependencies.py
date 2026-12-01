"""FastAPI dependency injection factories.

Complies with AGENTS.md Architecture Rule #1 & Rule #2.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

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
