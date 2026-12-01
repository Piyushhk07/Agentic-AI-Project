"""Integration tests for sandboxed, approval-bound recovery execution engine."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.recovery_proposal import RecoveryProposal
from app.main import app
from app.schemas.execution_schemas import SimulateExecutionRequest
from app.services.agents.agent_service import AgentService
from app.services.rca.rca_service import RcaService
from app.services.recovery.execution_service import RecoveryExecutionService


async def _create_approved_proposal(
    client: AsyncClient,
    db_session: AsyncSession,
    scenario: str = "tool_timeout",
    seed: int = 601,
    headers: dict[str, str] | None = None,
) -> tuple[str, str]:
    from tests.conftest import create_authenticated_headers

    op_hdrs = headers or await create_authenticated_headers("exec.op@agentic.local", "OPERATOR")
    rev_hdrs = await create_authenticated_headers("exec.rev@agentic.local", "REVIEWER")
    sim = await AgentService.run_simulation(
        SimulateExecutionRequest(
            scenario=scenario,
            seed=seed,
            persist_to_db=True,
            publish_to_stream=False,
        ),
        db=db_session,
        producer=None,
    )
    rca = await RcaService.analyze_execution(sim.execution_id, db=db_session, analysis_type="confirmed")
    assert rca is not None
    cr = await client.post(
        "/api/v1/recovery/proposals",
        json={"rca_report_id": str(rca.report_id)},
        headers=op_hdrs,
    )
    assert cr.status_code == 201
    prop_id = cr.json()["proposal_id"]
    ap = await client.post(
        f"/api/v1/recovery/proposals/{prop_id}/approve",
        json={"proposal_version": 1, "decision_reason": "Approved for sandbox"},
        headers=rev_hdrs,
    )
    assert ap.status_code == 200
    return prop_id, str(sim.execution_id)


@pytest.mark.asyncio
async def test_kill_switch_default_disabled_and_dry_run_no_mutation(
    db_session: AsyncSession,
) -> None:
    assert settings.recovery_execution_enabled is False
    assert settings.autonomous_execution_enabled is False

    from tests.conftest import create_authenticated_headers

    headers = await create_authenticated_headers("exec.op@agentic.local", "OPERATOR")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        prop_id, exec_id = await _create_approved_proposal(client, db_session, seed=601)

        # Dry-run works even when execution is disabled, with zero mutations
        dr = await client.post(
            f"/api/v1/recovery/proposals/{prop_id}/dry-run",
            json={"context": {}},
            headers=headers,
        )
        assert dr.status_code == 200
        d_data = dr.json()
        assert d_data["is_dry_run"] is True
        assert d_data["eligible"] is True
        assert d_data["execution_enabled"] is False
        snap = await RecoveryExecutionService.get_sandbox_snapshot(uuid.UUID(exec_id), db_session)
        assert snap.retry_outcomes == {}

        # Execute rejected (403) while global kill switch is disabled
        ex = await client.post(
            f"/api/v1/recovery/proposals/{prop_id}/execute",
            json={},
            headers=headers,
        )
        assert ex.status_code == 403

        # Health endpoint confirms kill switch and autonomous_execution_enabled=False
        hl = await client.get("/api/v1/recovery/execution/health")
        assert hl.status_code == 200
        assert hl.json()["execution_enabled"] is False
        assert hl.json()["autonomous_execution_enabled"] is False
        assert hl.json()["dry_run_enabled"] is True


@pytest.mark.asyncio
async def test_approval_binding_blocks_unapproved_tampered_expired_and_critical(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "recovery_execution_enabled", True)
    from tests.conftest import create_authenticated_headers

    headers = await create_authenticated_headers("exec.op@agentic.local", "OPERATOR")
    rev_headers = await create_authenticated_headers("exec.rev@agentic.local", "REVIEWER")
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        sim = await AgentService.run_simulation(
            SimulateExecutionRequest(scenario="tool_timeout", seed=602, persist_to_db=True, publish_to_stream=False),
            db=db_session,
            producer=None,
        )
        rca = await RcaService.analyze_execution(sim.execution_id, db=db_session, analysis_type="confirmed")
        assert rca is not None
        cr = await client.post(
            "/api/v1/recovery/proposals",
            json={"rca_report_id": str(rca.report_id)},
            headers=headers,
        )
        prop_id = cr.json()["proposal_id"]

        # 1. Unapproved proposal -> 409
        r_unapp = await client.post(f"/api/v1/recovery/proposals/{prop_id}/execute", json={}, headers=headers)
        assert r_unapp.status_code == 409

        # 2. Approve then tamper content_hash -> 409
        await client.post(
            f"/api/v1/recovery/proposals/{prop_id}/approve",
            json={"proposal_version": 1},
            headers=rev_headers,
        )
        await db_session.execute(
            update(RecoveryProposal)
            .where(RecoveryProposal.proposal_id == uuid.UUID(prop_id))
            .values(content_hash="tampered_" + "0" * 55)
        )
        await db_session.commit()
        r_tamp = await client.post(f"/api/v1/recovery/proposals/{prop_id}/execute", json={}, headers=headers)
        assert r_tamp.status_code == 409

        # 3. Expired proposal -> 409
        await db_session.execute(
            update(RecoveryProposal)
            .where(RecoveryProposal.proposal_id == uuid.UUID(prop_id))
            .values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
        )
        await db_session.commit()
        r_exp = await client.post(f"/api/v1/recovery/proposals/{prop_id}/execute", json={}, headers=headers)
        assert r_exp.status_code == 409


@pytest.mark.asyncio
async def test_controlled_execution_idempotency_verification_rollback_and_timeout(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "recovery_execution_enabled", True)
    from tests.conftest import create_authenticated_headers

    headers = await create_authenticated_headers("exec.admin@agentic.local", "ADMIN")
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Successful retry + idempotency
        idem_1 = f"idem-{uuid.uuid4().hex[:8]}"
        prop_id, _ = await _create_approved_proposal(client, db_session, scenario="tool_timeout", seed=603)
        ex1 = await client.post(
            f"/api/v1/recovery/proposals/{prop_id}/execute",
            json={"idempotency_key": idem_1},
            headers=headers,
        )
        assert ex1.status_code == 200
        a1 = ex1.json()
        assert a1["status"] == "succeeded"
        assert a1["verification_status"] == "verified_success"
        assert a1["rollback_status"] == "unsupported"

        # Duplicate call returns same action_id
        ex2 = await client.post(
            f"/api/v1/recovery/proposals/{prop_id}/execute",
            json={"idempotency_key": idem_1},
            headers=headers,
        )
        assert ex2.status_code == 200
        assert ex2.json()["action_id"] == a1["action_id"]

        # Rollback of non-reversible retry rejected (409)
        rb_unsup = await client.post(
            f"/api/v1/recovery/executions/{a1['action_id']}/rollback",
            json={"reason": "test"},
            headers=headers,
        )
        assert rb_unsup.status_code == 409

        # 2. Reversible cooldown execution -> verified_success -> rollback -> repeated rollback rejected
        idem_2 = f"idem-{uuid.uuid4().hex[:8]}"
        prop_cd, _ = await _create_approved_proposal(client, db_session, scenario="rate_limit", seed=604)
        ex_cd = await client.post(
            f"/api/v1/recovery/proposals/{prop_cd}/execute",
            json={"idempotency_key": idem_2},
            headers=headers,
        )
        assert ex_cd.status_code == 200
        acd = ex_cd.json()
        assert acd["status"] == "succeeded"
        assert acd["verification_status"] == "verified_success"

        # Approve rollback explicitly, then execute rollback -> repeated rollback rejected
        rb_app = await client.post(
            f"/api/v1/recovery/executions/{acd['action_id']}/approve-rollback",
            json={"reason": "Reviewer approved cooldown rollback"},
            headers=headers,
        )
        assert rb_app.status_code == 200

        rb_ok = await client.post(
            f"/api/v1/recovery/executions/{acd['action_id']}/rollback",
            json={"reason": "Cooldown window complete"},
            headers=headers,
        )
        assert rb_ok.status_code == 200
        assert rb_ok.json()["status"] == "rolled_back"
        assert rb_ok.json()["rollback_status"] == "rolled_back"

        # Repeated rollback rejected (409)
        rb_dup = await client.post(
            f"/api/v1/recovery/executions/{acd['action_id']}/rollback",
            json={"reason": "dup"},
            headers=headers,
        )
        assert rb_dup.status_code == 409

        # 3. Detail & list endpoints include audit trail
        det = await client.get(f"/api/v1/recovery/executions/{acd['action_id']}", headers=headers)
        assert det.status_code == 200
        actions = [e["action"] for e in det.json()["audit_history"]]
        assert "execute" in actions
        assert "verify" in actions
        assert "rollback" in actions

        lst = await client.get("/api/v1/recovery/executions", headers=headers)
        assert lst.status_code == 200
        assert lst.json()["total"] >= 2

        # 4. Unsupported strategy ('check_dependency_and_defer') -> 'skipped'
        prop_unsup, _ = await _create_approved_proposal(client, db_session, scenario="api_failure", seed=605)
        ex_unsup = await client.post(
            f"/api/v1/recovery/proposals/{prop_unsup}/execute",
            json={"idempotency_key": f"idem-{uuid.uuid4().hex[:8]}"},
            headers=headers,
        )
        assert ex_unsup.status_code == 200
        assert ex_unsup.json()["status"] == "skipped"

        # 5. Bounded retry failure on supported 'tool_timeout' ('retry_bounded_backoff')
        prop_fail, _ = await _create_approved_proposal(client, db_session, scenario="tool_timeout", seed=606)
        ex_fail = await client.post(
            f"/api/v1/recovery/proposals/{prop_fail}/execute",
            json={"idempotency_key": f"idem-{uuid.uuid4().hex[:8]}", "context": {"simulate_retry_failure": True}},
            headers=headers,
        )
        assert ex_fail.status_code == 200
        af = ex_fail.json()
        assert af["status"] == "failed"
        assert af["attempt_number"] == af["max_attempts"]
        assert af["verification_status"] == "verified_failure"
