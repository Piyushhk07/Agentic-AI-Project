"""FastAPI dependency injection factories with JWT + RBAC enforcement."""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator, Callable, Coroutine
from typing import Any

from fastapi import Depends, Header, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rbac import has_permission
from app.core.security import decode_access_token
from app.db.models.audit import AuditLog
from app.db.models.user import User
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
    "get_current_user",
    "require_permission",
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


async def get_current_user(
    authorization: str | None = Header(default=None),
    db: AsyncSession | None = Depends(get_database_session),
) -> User:
    """Authenticate caller strictly via Bearer JWT access token and active User row.

    Caller-supplied X-Reviewer-Id headers are never trusted for identity.
    """
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token = authorization.split(" ", 1)[1].strip()
    payload = decode_access_token(token)
    if payload is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired access token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        user_id = uuid.UUID(str(payload["sub"]))
    except (KeyError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token subject",
            headers={"WWW-Authenticate": "Bearer"},
        ) from None

    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )

    user = await db.get(User, user_id)
    if user is None or user.account_status != "active":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User account is disabled or unavailable",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def require_permission(
    permission: str,
) -> Callable[..., Coroutine[Any, Any, User]]:
    """Dependency factory enforcing RBAC permission and auditing denials."""

    async def _checker(
        request: Request,
        current_user: User = Depends(get_current_user),
        db: AsyncSession | None = Depends(get_database_session),
    ) -> User:
        if not has_permission(current_user.role, permission):
            if db is not None:
                db.add(
                    AuditLog(
                        entity_type="authorization",
                        entity_id=current_user.user_id,
                        action="authorization_denied",
                        actor=f"{current_user.email} ({current_user.user_id})",
                        details={
                            "role": current_user.role,
                            "required_permission": permission,
                            "path": str(request.url.path),
                            "method": request.method,
                        },
                    )
                )
                await db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Permission '{permission}' required",
            )
        return current_user

    return _checker
