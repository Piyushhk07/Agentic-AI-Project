"""Task 1.7.0 Authentication, RBAC, Impersonation & Audit Attribution Tests."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient
from jose import jwt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import create_access_token, get_password_hash
from app.db.models.audit import AuditLog
from app.db.models.user import User
from app.main import app
from app.schemas.execution_schemas import SimulateExecutionRequest
from app.services.agents.agent_service import AgentService
from app.services.rca.rca_service import RcaService


@pytest.mark.asyncio
async def test_auth_login_refresh_rotation_reuse_detection_and_logout(
    db_session: AsyncSession,
) -> None:
    """Validate login, /me, refresh rotation, reuse family revocation, and logout."""
    email = f"auth.{uuid.uuid4().hex[:8]}@agentic.local"
    password = "StrongPassword123!"
    user = User(
        user_id=uuid.uuid4(),
        email=email,
        password_hash=get_password_hash(password),
        display_name="Auth Tester",
        role="OPERATOR",
        account_status="active",
    )
    db_session.add(user)
    await db_session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Invalid password & unknown user return generic 401
        r_bad_pw = await client.post(
            "/api/v1/auth/login",
            json={"email": email, "password": "WrongPassword!"},
        )
        assert r_bad_pw.status_code == 401
        r_unknown = await client.post(
            "/api/v1/auth/login",
            json={"email": "nobody@agentic.local", "password": password},
        )
        assert r_unknown.status_code == 401
        assert r_bad_pw.json()["detail"] == r_unknown.json()["detail"]

        # 2. Valid login (case-insensitive email)
        r_ok = await client.post(
            "/api/v1/auth/login",
            json={"email": email.upper(), "password": password},
        )
        assert r_ok.status_code == 200
        body = r_ok.json()
        access_1 = body["access_token"]
        assert body["user"]["email"] == email
        assert "password_hash" not in body["user"]
        cookie_1 = r_ok.cookies.get(settings.auth_cookie_name)
        assert cookie_1 is not None

        # 3. /me succeeds with Bearer token
        me = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {access_1}"})
        assert me.status_code == 200
        assert me.json()["role"] == "OPERATOR"

        # 4. Malformed, expired, wrong-signature, wrong-type tokens rejected
        assert (
            await client.get("/api/v1/auth/me", headers={"Authorization": "Bearer bad.jwt"})
        ).status_code == 401
        expired_tok = create_access_token(
            user_id=user.user_id,
            email=email,
            role="OPERATOR",
            expires_delta=timedelta(seconds=-10),
        )
        assert (
            await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {expired_tok}"})
        ).status_code == 401
        bad_sig = jwt.encode(
            {
                "sub": str(user.user_id),
                "type": "access",
                "iss": settings.jwt_issuer,
                "aud": settings.jwt_audience,
                "exp": datetime.now(UTC) + timedelta(minutes=5),
            },
            "wrong-secret-key-0000000000000000",
            algorithm="HS256",
        )
        assert (
            await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {bad_sig}"})
        ).status_code == 401

        # 5. Refresh rotates token
        r_ref = await client.post(
            "/api/v1/auth/refresh", cookies={settings.auth_cookie_name: cookie_1}
        )
        assert r_ref.status_code == 200
        cookie_2 = r_ref.cookies.get(settings.auth_cookie_name)
        assert cookie_2 is not None and cookie_2 != cookie_1

        # 6. Reuse of old refresh token revokes entire family -> cookie_2 also invalidated!
        r_reuse = await client.post(
            "/api/v1/auth/refresh", cookies={settings.auth_cookie_name: cookie_1}
        )
        assert r_reuse.status_code == 401
        r_family_revoked = await client.post(
            "/api/v1/auth/refresh", cookies={settings.auth_cookie_name: cookie_2}
        )
        assert r_family_revoked.status_code == 401

        # 7. Login again & logout invalidates refresh session
        r_ok2 = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
        cookie_3 = r_ok2.cookies.get(settings.auth_cookie_name)
        assert cookie_3 is not None
        r_out = await client.post(
            "/api/v1/auth/logout", cookies={settings.auth_cookie_name: cookie_3}
        )
        assert r_out.status_code == 204
        assert (
            await client.post("/api/v1/auth/refresh", cookies={settings.auth_cookie_name: cookie_3})
        ).status_code == 401


@pytest.mark.asyncio
async def test_rbac_impersonation_self_approval_and_admin_user_management(
    db_session: AsyncSession,
    admin_headers: dict[str, str],
    operator_headers: dict[str, str],
    reviewer_headers: dict[str, str],
    viewer_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Enforce RBAC matrix, block X-Reviewer-Id spoofing, block self-approval, and audit denials."""
    monkeypatch.setattr(settings, "recovery_execution_enabled", True)
    sim = await AgentService.run_simulation(
        SimulateExecutionRequest(
            scenario="rate_limit", seed=9701, persist_to_db=True, publish_to_stream=False
        ),
        db=db_session,
        producer=None,
    )
    rca = await RcaService.analyze_execution(
        sim.execution_id, db_session, analysis_type="confirmed"
    )
    assert rca is not None

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Anonymous read & privileged requests rejected (401)
        assert (await client.get("/api/v1/recovery/proposals")).status_code == 401
        assert (await client.get("/api/v1/recovery/mutations")).status_code == 401
        assert (await client.get("/api/v1/recovery/audit-logs")).status_code == 401
        assert (
            await client.post(
                "/api/v1/recovery/proposals",
                json={"rca_report_id": str(rca.report_id)},
                headers={"X-Reviewer-Id": "alice.sre"},
            )
        ).status_code == 401

        # 2. VIEWER can read proposals/mutations, cannot create/approve/execute/read audit/manage users
        assert (
            await client.get("/api/v1/recovery/proposals", headers=viewer_headers)
        ).status_code == 200
        assert (
            await client.get("/api/v1/recovery/mutations", headers=viewer_headers)
        ).status_code == 200
        assert (
            await client.get("/api/v1/recovery/audit-logs", headers=viewer_headers)
        ).status_code == 403
        assert (
            await client.post(
                "/api/v1/recovery/proposals",
                json={"rca_report_id": str(rca.report_id)},
                headers=viewer_headers,
            )
        ).status_code == 403

        # 3. OPERATOR creates proposal; OPERATOR cannot approve; ADMIN cannot self-approve own proposal
        pr_op = await client.post(
            "/api/v1/recovery/proposals",
            json={"rca_report_id": str(rca.report_id)},
            headers=operator_headers,
        )
        assert pr_op.status_code == 201
        pid = pr_op.json()["proposal_id"]

        assert (
            await client.post(
                f"/api/v1/recovery/proposals/{pid}/approve",
                json={"proposal_version": 1, "decision_reason": "Self"},
                headers=operator_headers,
            )
        ).status_code == 403

        # Spoofing X-Reviewer-Id header does NOT override authenticated JWT identity
        ap_spoof = await client.post(
            f"/api/v1/recovery/proposals/{pid}/approve",
            json={"proposal_version": 1, "decision_reason": "Spoofed"},
            headers={**reviewer_headers, "X-Reviewer-Id": "spoofed.boss@evil.local"},
        )
        assert ap_spoof.status_code == 200
        assert ap_spoof.json()["reviewer_id"] == "reviewer.test@agentic.local"

        # 4. REVIEWER cannot execute (403); OPERATOR executes (200)
        assert (
            await client.post(
                f"/api/v1/recovery/proposals/{pid}/execute", json={}, headers=reviewer_headers
            )
        ).status_code == 403
        ex_op = await client.post(
            f"/api/v1/recovery/proposals/{pid}/execute",
            json={"idempotency_key": f"rbac-{pid}"},
            headers=operator_headers,
        )
        assert ex_op.status_code == 200

        # 5. Self-approval blocked even for ADMIN if ADMIN created the proposal
        sim2 = await AgentService.run_simulation(
            SimulateExecutionRequest(
                scenario="tool_timeout", seed=9702, persist_to_db=True, publish_to_stream=False
            ),
            db=db_session,
            producer=None,
        )
        rca2 = await RcaService.analyze_execution(
            sim2.execution_id, db_session, analysis_type="confirmed"
        )
        assert rca2 is not None
        pr_adm = await client.post(
            "/api/v1/recovery/proposals",
            json={"rca_report_id": str(rca2.report_id)},
            headers=admin_headers,
        )
        assert pr_adm.status_code == 201
        pid2 = pr_adm.json()["proposal_id"]
        self_app = await client.post(
            f"/api/v1/recovery/proposals/{pid2}/approve",
            json={"proposal_version": 1, "decision_reason": "Self approve"},
            headers=admin_headers,
        )
        assert self_app.status_code == 403

        # 6. Admin user provisioning, role update, and account disablement
        new_email = f"managed.{uuid.uuid4().hex[:6]}@agentic.local"
        cr_u = await client.post(
            "/api/v1/users",
            json={
                "email": new_email,
                "password": "ManagedPassword123!",
                "display_name": "Managed User",
                "role": "VIEWER",
            },
            headers=admin_headers,
        )
        assert cr_u.status_code == 201
        uid = cr_u.json()["user_id"]
        assert (
            await client.patch(
                f"/api/v1/users/{uid}/role",
                json={"role": "REVIEWER", "reason": "Promote"},
                headers=admin_headers,
            )
        ).status_code == 200
        assert (
            await client.patch(
                f"/api/v1/users/{uid}/status",
                json={"account_status": "disabled", "reason": "Offboard"},
                headers=admin_headers,
            )
        ).status_code == 200
        assert (
            await client.post(
                "/api/v1/auth/login",
                json={"email": new_email, "password": "ManagedPassword123!"},
            )
        ).status_code == 401

        # 7. Authorization denials are recorded in audit_log
        denials = (
            (
                await db_session.execute(
                    select(AuditLog).where(AuditLog.action == "authorization_denied")
                )
            )
            .scalars()
            .all()
        )
        assert len(denials) >= 1
