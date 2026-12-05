"""Agent registration and credential management API routes."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_database_session, require_permission
from app.core.rbac import Permission
from app.db.models.user import User
from app.schemas.agent_schemas import (
    AgentCreateRequest,
    AgentCredentialCreateRequest,
    AgentCredentialIssuedResponse,
    AgentCredentialSummaryResponse,
    AgentResponse,
)
from app.services.agents.agent_auth_service import AgentAuthService

router = APIRouter(prefix="/agents", tags=["Agents"])


def _require_db(db: AsyncSession | None) -> AsyncSession:
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    return db


@router.post(
    "",
    response_model=AgentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register an external AI agent",
)
async def register_agent(
    payload: AgentCreateRequest,
    current_user: User = Depends(require_permission(Permission.SYSTEM_CONFIGURE)),
    db: AsyncSession | None = Depends(get_database_session),
) -> AgentResponse:
    """Register an external agent definition (ADMIN only)."""
    return await AgentAuthService.register_agent(payload, current_user, _require_db(db))


@router.get(
    "",
    response_model=list[AgentResponse],
    summary="List registered AI agents",
)
async def list_agents(
    _current_user: User = Depends(require_permission(Permission.EXECUTIONS_READ)),
    db: AsyncSession | None = Depends(get_database_session),
) -> list[AgentResponse]:
    """List registered external and simulator agents."""
    return await AgentAuthService.list_agents(_require_db(db))


@router.post(
    "/{agent_id}/credentials",
    response_model=AgentCredentialIssuedResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Issue an agent ingestion API key",
)
async def issue_agent_credential(
    agent_id: uuid.UUID,
    payload: AgentCredentialCreateRequest,
    current_user: User = Depends(require_permission(Permission.SYSTEM_CONFIGURE)),
    db: AsyncSession | None = Depends(get_database_session),
) -> AgentCredentialIssuedResponse:
    """Issue a least-privilege hashed API key for an agent (plaintext returned once)."""
    return await AgentAuthService.issue_credential(
        agent_id=agent_id,
        label=payload.label,
        actor=current_user,
        db=_require_db(db),
    )


@router.post(
    "/{agent_id}/credentials/{credential_id}/rotate",
    response_model=AgentCredentialIssuedResponse,
    summary="Rotate an agent ingestion API key",
)
async def rotate_agent_credential(
    agent_id: uuid.UUID,
    credential_id: uuid.UUID,
    current_user: User = Depends(require_permission(Permission.SYSTEM_CONFIGURE)),
    db: AsyncSession | None = Depends(get_database_session),
) -> AgentCredentialIssuedResponse:
    """Revoke an existing agent credential and issue a replacement key."""
    return await AgentAuthService.rotate_credential(
        agent_id=agent_id,
        credential_id=credential_id,
        actor=current_user,
        db=_require_db(db),
    )


@router.post(
    "/{agent_id}/credentials/{credential_id}/revoke",
    response_model=AgentCredentialSummaryResponse,
    summary="Revoke an agent ingestion API key",
)
async def revoke_agent_credential(
    agent_id: uuid.UUID,
    credential_id: uuid.UUID,
    current_user: User = Depends(require_permission(Permission.SYSTEM_CONFIGURE)),
    db: AsyncSession | None = Depends(get_database_session),
) -> AgentCredentialSummaryResponse:
    """Immediately revoke an agent API key."""
    return await AgentAuthService.revoke_credential(
        agent_id=agent_id,
        credential_id=credential_id,
        actor=current_user,
        db=_require_db(db),
    )
