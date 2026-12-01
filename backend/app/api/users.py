"""Admin-only user management endpoints."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_database_session, require_permission
from app.core.rbac import Permission
from app.db.models.user import User
from app.schemas.auth_schemas import (
    UserCreateRequest,
    UserListResponse,
    UserResponse,
    UserRoleUpdateRequest,
    UserStatusUpdateRequest,
)
from app.services.auth.user_service import UserService

router = APIRouter(prefix="/users", tags=["users"])


@router.get("", response_model=UserListResponse, summary="List platform users (ADMIN only)")
async def list_users(
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    search: str | None = Query(None),
    _admin: User = Depends(require_permission(Permission.USERS_MANAGE)),
    db: AsyncSession | None = Depends(get_database_session),
) -> UserListResponse:
    """List user accounts without exposing password hashes."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    return await UserService.list_users(db=db, skip=skip, limit=limit, search=search)


@router.post(
    "",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a user account (ADMIN only)",
)
async def create_user(
    payload: UserCreateRequest,
    admin: User = Depends(require_permission(Permission.USERS_MANAGE)),
    db: AsyncSession | None = Depends(get_database_session),
) -> UserResponse:
    """Provision a new user account with Argon2id password hashing."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    return await UserService.create_user(payload=payload, actor=admin, db=db)


@router.patch(
    "/{user_id}/role",
    response_model=UserResponse,
    summary="Assign a role to a user (ADMIN only)",
)
async def update_user_role(
    user_id: uuid.UUID,
    payload: UserRoleUpdateRequest,
    admin: User = Depends(require_permission(Permission.USERS_MANAGE)),
    db: AsyncSession | None = Depends(get_database_session),
) -> UserResponse:
    """Update a user's RBAC role and record an audit event."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    return await UserService.update_role(
        target_user_id=user_id, payload=payload, actor=admin, db=db
    )


@router.patch(
    "/{user_id}/status",
    response_model=UserResponse,
    summary="Enable, disable, or lock a user account (ADMIN only)",
)
async def update_user_status(
    user_id: uuid.UUID,
    payload: UserStatusUpdateRequest,
    admin: User = Depends(require_permission(Permission.USERS_MANAGE)),
    db: AsyncSession | None = Depends(get_database_session),
) -> UserResponse:
    """Update account status and revoke active refresh sessions when disabled/locked."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    return await UserService.update_status(
        target_user_id=user_id, payload=payload, actor=admin, db=db
    )
