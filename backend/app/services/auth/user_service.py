"""Admin-only user provisioning, role assignment, and account lifecycle service."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi import HTTPException, status
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rbac import VALID_ROLES
from app.core.security import get_password_hash
from app.db.models.audit import AuditLog
from app.db.models.refresh_session import RefreshSession
from app.db.models.user import User
from app.schemas.auth_schemas import (
    UserCreateRequest,
    UserListResponse,
    UserResponse,
    UserRoleUpdateRequest,
    UserStatusUpdateRequest,
)
from app.services.auth.auth_service import _to_user_response


class UserService:
    """Manages platform users and RBAC role assignments."""

    @classmethod
    async def list_users(
        cls,
        db: AsyncSession,
        skip: int = 0,
        limit: int = 50,
        search: str | None = None,
    ) -> UserListResponse:
        filters = []
        if search:
            pat = f"%{search.strip()}%"
            filters.append(User.email.ilike(pat) | User.display_name.ilike(pat))

        total_stmt = select(func.count(User.user_id))
        items_stmt = select(User).order_by(User.created_at.desc())
        if filters:
            total_stmt = total_stmt.where(*filters)
            items_stmt = items_stmt.where(*filters)

        total = int((await db.execute(total_stmt)).scalar_one() or 0)
        rows = (await db.execute(items_stmt.offset(skip).limit(limit))).scalars().all()
        return UserListResponse(
            total=total,
            skip=skip,
            limit=limit,
            items=[_to_user_response(u) for u in rows],
        )

    @classmethod
    async def create_user(
        cls,
        payload: UserCreateRequest,
        actor: User,
        db: AsyncSession,
    ) -> UserResponse:
        if payload.role not in VALID_ROLES:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid role")

        normalized_email = payload.email.strip().lower()
        existing = (
            await db.execute(select(User).where(func.lower(User.email) == normalized_email))
        ).scalar_one_or_none()
        if existing is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A user with this email already exists",
            )

        user = User(
            user_id=uuid.uuid4(),
            email=normalized_email,
            password_hash=get_password_hash(payload.password),
            display_name=payload.display_name.strip(),
            role=payload.role,
            account_status="active",
        )
        db.add(user)
        db.add(
            AuditLog(
                entity_type="auth_user",
                entity_id=user.user_id,
                action="user_created",
                actor=f"{actor.email} ({actor.user_id})",
                details={"target_email": user.email, "role": user.role, "actor_role": actor.role},
            )
        )
        await db.commit()
        await db.refresh(user)
        return _to_user_response(user)

    @classmethod
    async def update_role(
        cls,
        target_user_id: uuid.UUID,
        payload: UserRoleUpdateRequest,
        actor: User,
        db: AsyncSession,
    ) -> UserResponse:
        if target_user_id == actor.user_id and payload.role != "ADMIN":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Administrators cannot demote their own account",
            )
        user = await db.get(User, target_user_id)
        if user is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

        prev_role = user.role
        user.role = payload.role
        db.add(
            AuditLog(
                entity_type="auth_user",
                entity_id=user.user_id,
                action="role_changed",
                actor=f"{actor.email} ({actor.user_id})",
                details={
                    "previous_role": prev_role,
                    "new_role": payload.role,
                    "reason": payload.reason,
                    "actor_role": actor.role,
                },
            )
        )
        await db.commit()
        await db.refresh(user)
        return _to_user_response(user)

    @classmethod
    async def update_status(
        cls,
        target_user_id: uuid.UUID,
        payload: UserStatusUpdateRequest,
        actor: User,
        db: AsyncSession,
    ) -> UserResponse:
        if target_user_id == actor.user_id and payload.account_status != "active":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Administrators cannot disable or lock their own account",
            )
        user = await db.get(User, target_user_id)
        if user is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

        prev_status = user.account_status
        user.account_status = payload.account_status
        if payload.account_status != "active":
            await db.execute(
                update(RefreshSession)
                .where(
                    RefreshSession.user_id == user.user_id,
                    RefreshSession.is_revoked.is_(False),
                )
                .values(is_revoked=True, revoked_at=datetime.now(UTC))
            )

        db.add(
            AuditLog(
                entity_type="auth_user",
                entity_id=user.user_id,
                action="account_status_changed",
                actor=f"{actor.email} ({actor.user_id})",
                details={
                    "previous_status": prev_status,
                    "new_status": payload.account_status,
                    "reason": payload.reason,
                    "actor_role": actor.role,
                },
            )
        )
        await db.commit()
        await db.refresh(user)
        return _to_user_response(user)
