"""Health and readiness check endpoints."""

from __future__ import annotations

import time

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.session import get_db

router = APIRouter(prefix="/health", tags=["Health"])


class ComponentHealth(BaseModel):
    """Health status of an infrastructure component."""

    model_config = ConfigDict(frozen=True)
    status: str
    latency_ms: float | None = None
    details: str | None = None


class HealthResponse(BaseModel):
    """Aggregate health status response."""

    model_config = ConfigDict(frozen=True)
    status: str
    environment: str
    components: dict[str, ComponentHealth]


@router.get("", response_model=HealthResponse, status_code=status.HTTP_200_OK)
async def check_health(db: AsyncSession | None = Depends(get_db)) -> HealthResponse:
    """Liveness and readiness health check for database and core services."""
    components: dict[str, ComponentHealth] = {}
    overall_status = "HEALTHY"

    # Database check
    if db is None:
        overall_status = "DEGRADED"
        components["database"] = ComponentHealth(
            status="UNHEALTHY",
            details="Database engine is not initialized (driver or connection unavailable).",
        )
    else:
        db_start = time.perf_counter()
        try:
            await db.execute(text("SELECT 1"))
            db_latency = (time.perf_counter() - db_start) * 1000
            components["database"] = ComponentHealth(
                status="HEALTHY",
                latency_ms=round(db_latency, 2),
            )
        except Exception as exc:
            overall_status = "DEGRADED"
            components["database"] = ComponentHealth(
                status="UNHEALTHY",
                details=str(exc),
            )

    # Local LLM configuration status
    components["ollama"] = ComponentHealth(
        status="CONFIGURED",
        details=f"Model: {settings.ollama_rca_model}, Context: {settings.ollama_context_length}",
    )

    return HealthResponse(
        status=overall_status,
        environment=settings.environment,
        components=components,
    )

