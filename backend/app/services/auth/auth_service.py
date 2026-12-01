"""Authentication, refresh-token rotation, and login rate-limiting service."""

from __future__ import annotations

import time
import uuid
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.rbac import ROLE_PERMISSIONS
from app.core.security import (
    create_access_token,
    generate_refresh_token,
    hash_refresh_token,
    verify_password,
)
from app.db.models.audit import AuditLog
from app.db.models.refresh_session import RefreshSession
from app.db.models.user import User
from app.schemas.auth_schemas import TokenResponse, UserResponse

_LOGIN_ATTEMPTS: dict[str, list[float]] = defaultdict(list)


def _check_login_rate_limit(key: str) -> None:
    """Reject excessive login attempts within the configured window."""
    now = time.monotonic()
    window = settings.login_rate_limit_window_seconds
    limit = settings.login_rate_limit_attempts
    recent = [ts for ts in _LOGIN_ATTEMPTS[key] if now - ts < window]
    _LOGIN_ATTEMPTS[key] = recent
    if len(recent) >= limit:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many login attempts; please try again later",
        )
    _LOGIN_ATTEMPTS[key].append(now)


def _to_user_response(user: User) -> UserResponse:
    return UserResponse(
        user_id=user.user_id,
        email=user.email,
        display_name=user.display_name,
        role=user.role,
        account_status=user.account_status,
        created_at=user.created_at,
        updated_at=user.updated_at,
        last_login_at=user.last_login_at,
        permissions=sorted(ROLE_PERMISSIONS.get(user.role, frozenset())),
    )


class AuthService:
    """Handles login, JWT issuance, refresh-token rotation, reuse detection, and logout."""

    @staticmethod
    async def _audit(
        db: AsyncSession,
        *,
        entity_id: uuid.UUID,
        action: str,
        actor: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        db.add(
            AuditLog(
                entity_type="auth_user",
                entity_id=entity_id,
                action=action,
                actor=actor,
                details=details or {},
            )
        )

    @classmethod
    async def login(
        cls,
        *,
        email: str,
        password: str,
        client_ip: str,
        db: AsyncSession,
    ) -> tuple[TokenResponse, str]:
        """Authenticate user and return ``(TokenResponse, raw_refresh_token)``."""
        normalized_email = email.strip().lower()
        _check_login_rate_limit(f"{client_ip}:{normalized_email}")

        user = (
            await db.execute(select(User).where(func.lower(User.email) == normalized_email))
        ).scalar_one_or_none()

        if user is None or not verify_password(password, user.password_hash):
            if user is not None:
                await cls._audit(
                    db,
                    entity_id=user.user_id,
                    action="login_failure",
                    actor=user.email,
                    details={"reason": "invalid_password", "role": user.role},
                )
                await db.commit()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid email or password",
            )

        if user.account_status != "active":
            await cls._audit(
                db,
                entity_id=user.user_id,
                action="login_failure",
                actor=user.email,
                details={"reason": f"account_{user.account_status}", "role": user.role},
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid email or password",
            )

        now = datetime.now(UTC)
        user.last_login_at = now
        raw_refresh = generate_refresh_token()
        session = RefreshSession(
            session_id=uuid.uuid4(),
            user_id=user.user_id,
            token_hash=hash_refresh_token(raw_refresh),
            family_id=uuid.uuid4(),
            is_revoked=False,
            expires_at=now + timedelta(days=settings.refresh_token_expire_days),
        )
        db.add(session)
        await cls._audit(
            db,
            entity_id=user.user_id,
            action="login_success",
            actor=f"{user.email} ({user.user_id})",
            details={"role": user.role, "session_id": str(session.session_id)},
        )
        await db.commit()
        await db.refresh(user)

        access = create_access_token(
            user_id=user.user_id,
            email=user.email,
            role=user.role,
        )
        resp = TokenResponse(
            access_token=access,
            expires_in_seconds=settings.access_token_expire_minutes * 60,
            user=_to_user_response(user),
        )
        return resp, raw_refresh

    @classmethod
    async def refresh(
        cls,
        *,
        raw_refresh_token: str | None,
        db: AsyncSession,
    ) -> tuple[TokenResponse, str]:
        """Validate and rotate a refresh token; revoke entire family on reuse."""
        if not raw_refresh_token:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing refresh token",
            )

        token_hash = hash_refresh_token(raw_refresh_token)
        session = (
            await db.execute(
                select(RefreshSession)
                .where(RefreshSession.token_hash == token_hash)
                .with_for_update()
            )
        ).scalar_one_or_none()

        if session is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid refresh token",
            )

        now = datetime.now(UTC)
        if session.is_revoked:
            # Refresh token reuse detected -> revoke entire token family
            await db.execute(
                update(RefreshSession)
                .where(RefreshSession.family_id == session.family_id)
                .values(is_revoked=True, revoked_at=now)
            )
            await cls._audit(
                db,
                entity_id=session.user_id,
                action="refresh_reuse_detected",
                actor=str(session.user_id),
                details={"family_id": str(session.family_id)},
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Refresh token revoked due to reuse detection",
            )

        if session.expires_at <= now:
            session.is_revoked = True
            session.revoked_at = now
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Refresh token expired",
            )

        user = await db.get(User, session.user_id)
        if user is None or user.account_status != "active":
            session.is_revoked = True
            session.revoked_at = now
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="User account is inactive",
            )

        new_raw = generate_refresh_token()
        new_session = RefreshSession(
            session_id=uuid.uuid4(),
            user_id=user.user_id,
            token_hash=hash_refresh_token(new_raw),
            family_id=session.family_id,
            is_revoked=False,
            expires_at=now + timedelta(days=settings.refresh_token_expire_days),
        )
        db.add(new_session)
        await db.flush()

        session.is_revoked = True
        session.revoked_at = now
        session.replaced_by_session_id = new_session.session_id
        await cls._audit(
            db,
            entity_id=user.user_id,
            action="refresh_rotated",
            actor=f"{user.email} ({user.user_id})",
            details={"role": user.role, "new_session_id": str(new_session.session_id)},
        )
        await db.commit()

        access = create_access_token(
            user_id=user.user_id,
            email=user.email,
            role=user.role,
        )
        resp = TokenResponse(
            access_token=access,
            expires_in_seconds=settings.access_token_expire_minutes * 60,
            user=_to_user_response(user),
        )
        return resp, new_raw

    @classmethod
    async def logout(
        cls,
        *,
        raw_refresh_token: str | None,
        db: AsyncSession,
    ) -> None:
        """Revoke the active refresh session if present."""
        if not raw_refresh_token:
            return
        token_hash = hash_refresh_token(raw_refresh_token)
        session = (
            await db.execute(select(RefreshSession).where(RefreshSession.token_hash == token_hash))
        ).scalar_one_or_none()
        if session is not None and not session.is_revoked:
            now = datetime.now(UTC)
            session.is_revoked = True
            session.revoked_at = now
            await cls._audit(
                db,
                entity_id=session.user_id,
                action="logout",
                actor=str(session.user_id),
                details={"session_id": str(session.session_id)},
            )
            await db.commit()
