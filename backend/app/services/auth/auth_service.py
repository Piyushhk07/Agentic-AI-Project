"""Authentication, Redis-backed rate limiting, refresh-token rotation, and health metrics."""

from __future__ import annotations

import hashlib
import logging
import time
import uuid
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

import redis.asyncio as aioredis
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
from app.schemas.auth_schemas import AuthHealthResponse, TokenResponse, UserResponse

logger = logging.getLogger(__name__)

# Fallback bounded limiter used ONLY when Redis is unavailable and fail_closed=False (dev/test)
_FALLBACK_LOGIN_ATTEMPTS: dict[str, list[float]] = defaultdict(list)

_RATE_LIMIT_LUA = """
local current = redis.call('INCR', KEYS[1])
if current == 1 then
    redis.call('PEXPIRE', KEYS[1], tonumber(ARGV[1]))
end
local pttl = redis.call('PTTL', KEYS[1])
return {current, pttl}
"""


def _hash_key_part(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _fallback_check_limit(key: str, limit: int, window_sec: int) -> int | None:
    """Strict bounded fallback limiter when Redis is unreachable; returns retry_after or None."""
    now = time.monotonic()
    bounded_limit = max(1, min(limit, 3))
    recent = [ts for ts in _FALLBACK_LOGIN_ATTEMPTS[key] if now - ts < window_sec]
    _FALLBACK_LOGIN_ATTEMPTS[key] = recent
    if len(recent) >= bounded_limit:
        oldest = min(recent)
        return max(1, int(window_sec - (now - oldest)))
    _FALLBACK_LOGIN_ATTEMPTS[key].append(now)
    return None


async def _check_login_rate_limit(
    *,
    normalized_email: str,
    client_ip: str,
    redis_client: aioredis.Redis | None = None,
) -> None:
    """Enforce atomic Redis-backed per-account and per-IP login rate limits."""
    window_sec = settings.login_rate_limit_window_seconds
    window_ms = window_sec * 1000
    acct_limit = settings.login_rate_limit_attempts
    ip_limit = max(acct_limit * 3, 20)

    acct_key = f"auth:rl:acct:{_hash_key_part(normalized_email)}"
    ip_key = f"auth:rl:ip:{_hash_key_part(client_ip)}"

    owns_client = redis_client is None
    client = redis_client
    try:
        if client is None:
            client = aioredis.from_url(
                settings.redis_url,
                decode_responses=True,
                encoding="utf-8",
                socket_connect_timeout=1.0,
                socket_timeout=1.0,
            )

        acct_res = await client.eval(_RATE_LIMIT_LUA, 1, acct_key, window_ms)
        acct_count, acct_pttl = int(acct_res[0]), int(acct_res[1])
        if acct_count > acct_limit:
            retry_after = max(1, (acct_pttl + 999) // 1000)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many login attempts; please try again later",
                headers={"Retry-After": str(retry_after)},
            )

        ip_res = await client.eval(_RATE_LIMIT_LUA, 1, ip_key, window_ms)
        ip_count, ip_pttl = int(ip_res[0]), int(ip_res[1])
        if ip_count > ip_limit:
            retry_after = max(1, (ip_pttl + 999) // 1000)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many login attempts from this IP; please try again later",
                headers={"Retry-After": str(retry_after)},
            )
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("Redis login rate limiter unavailable: %s", exc)
        if settings.auth_rate_limit_fail_closed:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Authentication rate limiter unavailable",
            ) from None
        retry = _fallback_check_limit(acct_key, acct_limit, window_sec)
        if retry is not None:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many login attempts; please try again later",
                headers={"Retry-After": str(retry)},
            ) from None
    finally:
        if owns_client and client is not None:
            await client.aclose()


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
    """Handles login, JWT issuance, refresh-token rotation, reuse detection, and health."""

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
        redis_client: aioredis.Redis | None = None,
    ) -> tuple[TokenResponse, str]:
        """Authenticate user and return ``(TokenResponse, raw_refresh_token)``."""
        normalized_email = email.strip().lower()
        try:
            await _check_login_rate_limit(
                normalized_email=normalized_email,
                client_ip=client_ip,
                redis_client=redis_client,
            )
        except HTTPException as rl_exc:
            if rl_exc.status_code == status.HTTP_429_TOO_MANY_REQUESTS:
                await cls._audit(
                    db,
                    entity_id=uuid.UUID(int=0),
                    action="login_failure",
                    actor=_hash_key_part(normalized_email)[:16],
                    details={
                        "reason": "rate_limited",
                        "client_ip_hash": _hash_key_part(client_ip)[:16],
                    },
                )
                await db.commit()
            raise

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

    @classmethod
    async def get_auth_health(cls, db: AsyncSession | None) -> AuthHealthResponse:
        """Return non-sensitive authentication & Redis rate-limiter health metrics."""
        redis_ok = False
        client: aioredis.Redis | None = None
        try:
            client = aioredis.from_url(
                settings.redis_url,
                decode_responses=True,
                socket_connect_timeout=1.0,
                socket_timeout=1.0,
            )
            redis_ok = bool(await client.ping())
        except Exception:
            redis_ok = False
        finally:
            if client is not None:
                await client.aclose()

        if db is None:
            return AuthHealthResponse(redis_rate_limiter_healthy=redis_ok)

        login_ok = int(
            (
                await db.execute(
                    select(func.count())
                    .select_from(AuditLog)
                    .where(AuditLog.action == "login_success")
                )
            ).scalar_one()
            or 0
        )
        login_fail = int(
            (
                await db.execute(
                    select(func.count())
                    .select_from(AuditLog)
                    .where(AuditLog.action == "login_failure")
                )
            ).scalar_one()
            or 0
        )
        rl_reject = int(
            (
                await db.execute(
                    select(func.count())
                    .select_from(AuditLog)
                    .where(
                        AuditLog.action == "login_failure",
                        AuditLog.details["reason"].astext == "rate_limited",
                    )
                )
            ).scalar_one()
            or 0
        )
        ref_ok = int(
            (
                await db.execute(
                    select(func.count())
                    .select_from(AuditLog)
                    .where(AuditLog.action == "refresh_rotated")
                )
            ).scalar_one()
            or 0
        )
        ref_reuse = int(
            (
                await db.execute(
                    select(func.count())
                    .select_from(AuditLog)
                    .where(AuditLog.action == "refresh_reuse_detected")
                )
            ).scalar_one()
            or 0
        )
        revoked_cnt = int(
            (
                await db.execute(
                    select(func.count(RefreshSession.session_id)).where(
                        RefreshSession.is_revoked.is_(True)
                    )
                )
            ).scalar_one()
            or 0
        )
        return AuthHealthResponse(
            login_success_count=login_ok,
            login_failure_count=login_fail,
            rate_limit_rejection_count=rl_reject,
            refresh_success_count=ref_ok,
            refresh_reuse_detection_count=ref_reuse,
            revoked_sessions_count=revoked_cnt,
            redis_rate_limiter_healthy=redis_ok,
        )
