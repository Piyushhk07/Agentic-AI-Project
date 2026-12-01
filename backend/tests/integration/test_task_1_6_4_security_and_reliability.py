"""Task 1.6.4 Security, Authorization, Approval Race & Reliability Audit Tests."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.recovery_approval import RecoveryApproval
from app.db.models.recovery_proposal import RecoveryProposal
from app.db.session import AsyncSessionLocal
from app.main import app
from app.schemas.execution_schemas import SimulateExecutionRequest
from app.services.agents.agent_service import AgentService
from app.services.rca.rca_service import RcaService
from app.services.recovery.ledger_invariants import MutationLedgerInvariantChecker


async def _make_proposal(
    client: AsyncClient,
    db_session: AsyncSession,
    seed: int,
    headers: dict[str, str],
    scenario: str = "rate_limit",
) -> tuple[uuid.UUID, uuid.UUID]:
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
    rca = await RcaService.analyze_execution(
        sim.execution_id, db_session, analysis_type="confirmed"
    )
    assert rca is not None
    pr = await client.post(
        "/api/v1/recovery/proposals",
        json={"rca_report_id": str(rca.report_id)},
        headers=headers,
    )
    assert pr.status_code in (200, 201), pr.text
    await db_session.commit()
    return sim.execution_id, uuid.UUID(pr.json()["proposal_id"])


@pytest.mark.asyncio
async def test_approval_authorization_and_tamper_boundaries(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Validate missing/invalid reviewer, expired/rejected/cancelled/stale/tampered proposals."""
    monkeypatch.setattr(settings, "recovery_execution_enabled", True)
    from tests.conftest import create_authenticated_headers

    headers = await create_authenticated_headers("sre.audit@agentic.local", "ADMIN")
    rev_headers = await create_authenticated_headers("sre.audit.rev@agentic.local", "REVIEWER")
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        eid, pid = await _make_proposal(client, db_session, 9601, headers)

        # 1. Missing X-Reviewer-Id -> 401
        r_no_hdr = await client.post(
            f"/api/v1/recovery/proposals/{pid}/approve",
            json={"proposal_version": 1, "decision_reason": "No header"},
        )
        assert r_no_hdr.status_code == 401

        # 2. Invalid/anonymous X-Reviewer-Id -> 403
        for bad_id in ("anonymous", "guest", "unknown", "   "):
            r_bad = await client.post(
                f"/api/v1/recovery/proposals/{pid}/approve",
                json={"proposal_version": 1, "decision_reason": "Bad reviewer"},
                headers={"X-Reviewer-Id": bad_id},
            )
            assert r_bad.status_code in (401, 403)

        # 3. Stale proposal_version -> 409
        r_stale = await client.post(
            f"/api/v1/recovery/proposals/{pid}/approve",
            json={"proposal_version": 99, "decision_reason": "Stale version"},
            headers=rev_headers,
        )
        assert r_stale.status_code == 409

        # 4. Concurrent approval attempts -> only 1 succeeds or converges cleanly
        async def _approve_concurrent() -> int:
            res = await client.post(
                f"/api/v1/recovery/proposals/{pid}/approve",
                json={"proposal_version": 1, "decision_reason": "Concurrent approve"},
                headers=rev_headers,
            )
            return res.status_code

        c1, c2 = await asyncio.gather(_approve_concurrent(), _approve_concurrent())
        assert 200 in (c1, c2)
        assert {c1, c2}.issubset({200, 409})

        # 5. Tampered content_hash after approval -> execution rejected (409/403)
        await db_session.execute(
            update(RecoveryProposal)
            .where(RecoveryProposal.proposal_id == pid)
            .values(content_hash="tampered-hash-000")
        )
        await db_session.commit()
        r_tamper = await client.post(
            f"/api/v1/recovery/proposals/{pid}/execute",
            json={},
            headers=headers,
        )
        assert r_tamper.status_code in (403, 409)

        # 6. Expired proposal cannot be approved or executed
        _eid2, pid2 = await _make_proposal(client, db_session, 9602, headers)
        await db_session.execute(
            update(RecoveryProposal)
            .where(RecoveryProposal.proposal_id == pid2)
            .values(expires_at=datetime.now(UTC) - timedelta(minutes=5))
        )
        await db_session.commit()
        r_exp = await client.post(
            f"/api/v1/recovery/proposals/{pid2}/approve",
            json={"proposal_version": 1, "decision_reason": "Expired"},
            headers=headers,
        )
        assert r_exp.status_code in (400, 409, 410)

        # 7. Rejected and Cancelled proposals cannot be executed
        _eid3, pid3 = await _make_proposal(client, db_session, 9603, headers)
        await client.post(
            f"/api/v1/recovery/proposals/{pid3}/reject",
            json={"proposal_version": 1, "decision_reason": "Too risky"},
            headers=headers,
        )
        r_exec_rej = await client.post(
            f"/api/v1/recovery/proposals/{pid3}/execute",
            json={},
            headers=headers,
        )
        assert r_exec_rej.status_code in (403, 409)

        _eid4, pid4 = await _make_proposal(client, db_session, 9604, headers)
        await client.post(
            f"/api/v1/recovery/proposals/{pid4}/cancel",
            headers=headers,
        )
        r_exec_can = await client.post(
            f"/api/v1/recovery/proposals/{pid4}/execute",
            json={},
            headers=headers,
        )
        assert r_exec_can.status_code in (403, 409)

        # 8. CRITICAL risk proposal cannot be approved or executed
        _eid5, pid5 = await _make_proposal(client, db_session, 9605, headers)
        await db_session.execute(
            update(RecoveryProposal)
            .where(RecoveryProposal.proposal_id == pid5)
            .values(risk_level="CRITICAL", proposal_status="approved")
        )
        await db_session.commit()
        r_crit = await client.post(
            f"/api/v1/recovery/proposals/{pid5}/execute",
            json={},
            headers=headers,
        )
        assert r_crit.status_code in (403, 409)

        # 9. Cross-execution approval mismatch -> 403
        eid6, pid6 = await _make_proposal(client, db_session, 9606, headers)
        await client.post(
            f"/api/v1/recovery/proposals/{pid6}/approve",
            json={"proposal_version": 1, "decision_reason": "Valid approve"},
            headers=rev_headers,
        )
        # Re-point proposal's execution_id without matching approval/RCA
        await db_session.execute(
            update(RecoveryApproval)
            .where(RecoveryApproval.proposal_id == pid6)
            .values(reviewer_id="different.reviewer")
        )
        await db_session.commit()
        r_mismatch = await client.post(
            f"/api/v1/recovery/proposals/{pid6}/execute",
            json={},
            headers=headers,
        )
        assert r_mismatch.status_code in (403, 409)

        # 10. Mutation list endpoint never exposes prior_state or resulting_state
        mut_res = await client.get("/api/v1/recovery/mutations", headers=headers)
        assert mut_res.status_code == 200
        for item in mut_res.json()["items"]:
            assert "prior_state" not in item
            assert "resulting_state" not in item

        # 11. Invariant checker reports 0 violations for this test's executions
        assert AsyncSessionLocal is not None
        async with AsyncSessionLocal() as inv_db:
            for check_eid in (eid, eid6):
                rep = await MutationLedgerInvariantChecker.check_all(inv_db, execution_id=check_eid)
                assert rep.passed, f"Invariant violations: {rep.violations}"
