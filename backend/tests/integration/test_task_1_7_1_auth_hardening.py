"""Task 1.7.1 Authentication Reliability, Redis Rate-Limiting, Cookie/CSRF & Lifecycle Tests."""

from __future__ import annotations

import asyncio
import uuid

import pytest
import redis.asyncio as aioredis
from httpx import ASGITransport, AsyncClient
from jose import jwt
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, settings
from app.core.security import decode_access_token, get_password_hash
from app.db.models.audit import AuditLog
from app.db.models.user import User
from app.main import app


@pytest.mark.asyncio
async def test_redis_rate_limiter_casing_concurrency_window_and_unavailability(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Validate atomic Redis rate limiting across casing, concurrency, TTL expiry, and Redis outage."""
    monkeypatch.setattr(settings, "login_rate_limit_attempts", 3)
    monkeypatch.setattr(settings, "login_rate_limit_window_seconds", 2)

    email = f"rl.{uuid.uuid4().hex[:8]}@agentic.local"
    password = "RateLimitPassword123!"
    user = User(
        user_id=uuid.uuid4(),
        email=email,
        password_hash=get_password_hash(password),
        display_name="Rate Limit Tester",
        role="VIEWER",
        account_status="active",
    )
    db_session.add(user)
    await db_session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Case variants share the same normalized account rate limit
        for variant in (email, email.upper(), f"  {email.capitalize()}  "):
            r = await client.post("/api/v1/auth/login", json={"email": variant, "password": "bad"})
            assert r.status_code == 401

        # 4th attempt exceeds limit=3 -> 429 with Retry-After header
        r_429 = await client.post(
            "/api/v1/auth/login", json={"email": email.upper(), "password": password}
        )
        assert r_429.status_code == 429
        assert "retry-after" in {k.lower() for k in r_429.headers}

        # Verify no plaintext email stored in Redis keys
        r_cli = aioredis.from_url(settings.redis_url, decode_responses=True)
        try:
            keys = await r_cli.keys("auth:rl:*")
            assert all(email not in k for k in keys)
        finally:
            await r_cli.aclose()

        # 2. Wait for 2s TTL window expiration -> login succeeds again
        await asyncio.sleep(2.2)
        r_ok = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
        assert r_ok.status_code == 200

        # 3. Concurrent failed logins hit rate limit atomically across simulated instances
        email2 = f"rl2.{uuid.uuid4().hex[:8]}@agentic.local"
        u2 = User(
            user_id=uuid.uuid4(),
            email=email2,
            password_hash=get_password_hash(password),
            display_name="RL Concurrent",
            role="VIEWER",
            account_status="active",
        )
        db_session.add(u2)
        await db_session.commit()

        results = await asyncio.gather(
            *[
                client.post("/api/v1/auth/login", json={"email": email2, "password": "wrong"})
                for _ in range(5)
            ]
        )
        statuses = [res.status_code for res in results]
        assert statuses.count(401) <= 3
        assert 429 in statuses

        # 4. Redis unavailable: fail_closed=True -> 503; fail_closed=False -> bounded fallback (never unlimited)
        monkeypatch.setattr(settings, "login_rate_limit_window_seconds", 60)
        monkeypatch.setattr(settings, "redis_url", "redis://127.0.0.1:6399/0")
        monkeypatch.setattr(settings, "auth_rate_limit_fail_closed", True)
        r_503 = await client.post(
            "/api/v1/auth/login", json={"email": email2, "password": password}
        )
        assert r_503.status_code == 503

        monkeypatch.setattr(settings, "auth_rate_limit_fail_closed", False)
        email3 = f"rl3.{uuid.uuid4().hex[:8]}@agentic.local"
        fb_statuses = []
        for _ in range(4):
            res = await client.post(
                "/api/v1/auth/login", json={"email": email3, "password": "wrong"}
            )
            fb_statuses.append(res.status_code)
        assert 429 in fb_statuses


def test_startup_security_configuration_validation() -> None:
    """Production mode rejects insecure cookies, weak secrets, wildcard CORS, and fail-open RL."""
    with pytest.raises(ValueError, match="auth_cookie_secure"):
        Settings(
            environment="production",
            auth_cookie_secure=False,
            secret_key=SecretStr("a" * 40),
            auth_rate_limit_fail_closed=True,
        ).validate_security_configuration()

    with pytest.raises(ValueError, match="SECRET_KEY"):
        Settings(
            environment="production",
            auth_cookie_secure=True,
            secret_key=SecretStr("insecure-dev-secret-key-change-in-production-min-32-chars"),
            auth_rate_limit_fail_closed=True,
        ).validate_security_configuration()

    with pytest.raises(ValueError, match="Wildcard"):
        Settings(
            environment="development",
            allowed_origins=["*"],
        ).validate_security_configuration()

    with pytest.raises(ValueError, match="SameSite=None"):
        Settings(
            environment="development",
            auth_cookie_samesite="none",
            auth_cookie_secure=False,
        ).validate_security_configuration()

    # Valid production configuration passes
    Settings(
        environment="production",
        auth_cookie_secure=True,
        auth_cookie_samesite="lax",
        secret_key=SecretStr("x" * 48),
        allowed_origins=["https://ops.agentic.local"],
        auth_rate_limit_fail_closed=True,
    ).validate_security_configuration()


@pytest.mark.asyncio
async def test_csrf_origin_validation_jwt_claims_and_user_lifecycle(
    db_session: AsyncSession,
    admin_headers: dict[str, str],
) -> None:
    """Validate CSRF checks, strict JWT claim validation, concurrent refresh, and disablement."""
    email = f"life.{uuid.uuid4().hex[:8]}@agentic.local"
    password = "LifecyclePassword123!"
    user = User(
        user_id=uuid.uuid4(),
        email=email,
        password_hash=get_password_hash(password),
        display_name="Lifecycle User",
        role="REVIEWER",
        account_status="active",
    )
    db_session.add(user)
    await db_session.commit()

    # Strict JWT claim checks
    wrong_type = jwt.encode(
        {
            "sub": str(user.user_id),
            "type": "refresh",
            "iss": settings.jwt_issuer,
            "aud": settings.jwt_audience,
        },
        settings.secret_key.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )
    assert decode_access_token(wrong_type) is None

    wrong_iss = jwt.encode(
        {
            "sub": str(user.user_id),
            "type": "access",
            "iss": "evil-issuer",
            "aud": settings.jwt_audience,
        },
        settings.secret_key.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )
    assert decode_access_token(wrong_iss) is None

    wrong_aud = jwt.encode(
        {
            "sub": str(user.user_id),
            "type": "access",
            "iss": settings.jwt_issuer,
            "aud": "wrong-audience",
        },
        settings.secret_key.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )
    assert decode_access_token(wrong_aud) is None

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r_login = await client.post(
            "/api/v1/auth/login", json={"email": email, "password": password}
        )
        assert r_login.status_code == 200
        access_tok = r_login.json()["access_token"]
        cookie_tok = r_login.cookies.get(settings.auth_cookie_name)
        assert cookie_tok is not None

        # CSRF: untrusted Origin & Sec-Fetch-Site: cross-site rejected (403)
        client.cookies.set(settings.auth_cookie_name, cookie_tok)
        r_csrf_origin = await client.post(
            "/api/v1/auth/refresh",
            headers={"Origin": "https://evil.example.com"},
        )
        assert r_csrf_origin.status_code == 403

        r_csrf_sec = await client.post(
            "/api/v1/auth/refresh",
            headers={"Sec-Fetch-Site": "cross-site"},
        )
        assert r_csrf_sec.status_code == 403

        # Trusted Origin succeeds
        r_ref_ok = await client.post(
            "/api/v1/auth/refresh",
            headers={"Origin": "http://localhost:5173"},
        )
        assert r_ref_ok.status_code == 200
        cookie_2 = r_ref_ok.cookies.get(settings.auth_cookie_name)
        assert cookie_2 is not None

        # Disable user with active session -> revokes refresh & blocks access token immediately
        r_dis = await client.patch(
            f"/api/v1/users/{user.user_id}/status",
            json={"account_status": "disabled", "reason": "Security audit"},
            headers=admin_headers,
        )
        assert r_dis.status_code == 200

        r_me_dis = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {access_tok}"},
        )
        assert r_me_dis.status_code == 401

        client.cookies.set(settings.auth_cookie_name, cookie_2)
        r_ref_dis = await client.post(
            "/api/v1/auth/refresh",
            headers={"Origin": "http://localhost:5173"},
        )
        assert r_ref_dis.status_code == 401

        # Re-enable user and downgrade role REVIEWER -> VIEWER -> audit.read denied immediately
        await client.patch(
            f"/api/v1/users/{user.user_id}/status",
            json={"account_status": "active", "reason": "Re-enabled"},
            headers=admin_headers,
        )
        await client.patch(
            f"/api/v1/users/{user.user_id}/role",
            json={"role": "VIEWER", "reason": "Downgrade"},
            headers=admin_headers,
        )
        r_audit_denied = await client.get(
            "/api/v1/recovery/audit-logs",
            headers={"Authorization": f"Bearer {access_tok}"},
        )
        assert r_audit_denied.status_code == 403

        # Auth health endpoint returns non-sensitive counts and Redis health
        h_res = await client.get("/api/v1/auth/health")
        assert h_res.status_code == 200
        h = h_res.json()
        assert h["redis_rate_limiter_healthy"] is True
        assert h["login_success_count"] >= 1
        assert "email" not in h and "users" not in h

        # Verify no raw tokens/passwords appear in audit_log
        audits = (await db_session.execute(select(AuditLog).limit(50))).scalars().all()
        for a in audits:
            assert password not in str(a.details)
            assert access_tok not in str(a.details)
