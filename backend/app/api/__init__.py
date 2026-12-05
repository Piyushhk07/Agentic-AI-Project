"""API router aggregation."""

from __future__ import annotations

from fastapi import APIRouter

from app.api import (
    agent_events,
    agents,
    auth,
    executions,
    health,
    observability,
    predictions,
    rca,
    recovery,
    telemetry,
    users,
)

api_router = APIRouter(prefix="/api/v1")

api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(users.router)
api_router.include_router(agents.router)
api_router.include_router(agent_events.router)
api_router.include_router(executions.router)
api_router.include_router(telemetry.router)
api_router.include_router(observability.router)
api_router.include_router(predictions.router)
api_router.include_router(rca.router)
api_router.include_router(recovery.router)

__all__ = ["api_router"]
