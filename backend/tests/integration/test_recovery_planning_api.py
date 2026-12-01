"""Integration tests for human-approved recovery planning, lifecycle, audit, and security."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import create_access_token
from app.db.models.rca import RcaReport
from app.db.models.recovery import RecoveryAction
from app.db.models.recovery_proposal import RecoveryProposal
from app.main import app
from app.schemas.execution_schemas import SimulateExecutionRequest
from app.services.agents.agent_service import AgentService
from app.services.prediction.shadow_prediction_service import ShadowPredictionService
from app.services.rca.rca_service import RcaService


@pytest.mark.asyncio
async def test_recovery_proposal_lifecycle_security_and_audit(
    db_session: AsyncSession,
) -> None:
    ShadowPredictionService.load_model("ml/artifacts/shadow_checkpoint_v1")
    sim = await AgentService.run_simulation(
        SimulateExecutionRequest(
            scenario="tool_timeout",
            seed=401,
            persist_to_db=True,
            publish_to_stream=False,
        ),
        db=db_session,
        producer=None,
    )
    rca = await RcaService.analyze_execution(sim.execution_id, db=db_session, analysis_type="confirmed")
    assert rca is not None

    from tests.conftest import create_authenticated_headers

    headers_dev = await create_authenticated_headers("alice.sre@agentic.local", "OPERATOR")
    headers_jwt = await create_authenticated_headers("bob.lead@agentic.local", "REVIEWER")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Unauthorized / anonymous rejected
        unauth = await client.post("/api/v1/recovery/proposals", json={"rca_report_id": str(rca.report_id)})
        assert unauth.status_code == 401

        anon = await client.post(
            "/api/v1/recovery/proposals",
            json={"rca_report_id": str(rca.report_id)},
            headers={"X-Reviewer-Id": "anonymous"},
        )
        assert anon.status_code in (401, 403)

        # 2. Client cannot inject risk_score (extra="forbid" -> 422)
        tamper_req = await client.post(
            "/api/v1/recovery/proposals",
            json={"rca_report_id": str(rca.report_id), "risk_score": 0.01},
            headers=headers_dev,
        )
        assert tamper_req.status_code == 422

        # 3. Invalid RCA reference -> 404
        missing_rca = await client.post(
            "/api/v1/recovery/proposals",
            json={"rca_report_id": str(uuid.uuid4())},
            headers=headers_dev,
        )
        assert missing_rca.status_code == 404

        # 4. Create proposal from confirmed RCA
        create_r = await client.post(
            "/api/v1/recovery/proposals",
            json={"rca_report_id": str(rca.report_id)},
            headers=headers_dev,
        )
        assert create_r.status_code == 201
        prop = create_r.json()
        prop_id = prop["proposal_id"]
        assert prop["proposal_status"] == "pending_approval"
        assert prop["execution_triggered"] is False
        assert prop["proposal_version"] == 1

        # 5. Duplicate creation is idempotent (returns same proposal_id)
        dup_r = await client.post(
            "/api/v1/recovery/proposals",
            json={"rca_report_id": str(rca.report_id)},
            headers=headers_dev,
        )
        assert dup_r.status_code == 201
        assert dup_r.json()["proposal_id"] == prop_id

        # 6. Stale proposal_version rejected (409) and audited
        stale_r = await client.post(
            f"/api/v1/recovery/proposals/{prop_id}/approve",
            json={"proposal_version": 99, "decision_reason": "stale"},
            headers=headers_jwt,
        )
        assert stale_r.status_code == 409

        # 7. Approve with valid version via JWT reviewer
        app_r = await client.post(
            f"/api/v1/recovery/proposals/{prop_id}/approve",
            json={"proposal_version": 1, "decision_reason": "Verified bounded backoff"},
            headers=headers_jwt,
        )
        assert app_r.status_code == 200
        assert app_r.json()["proposal_status"] == "approved"
        assert app_r.json()["reviewer_id"] == "bob.lead@agentic.local"
        assert app_r.json()["execution_triggered"] is False

        # 8. Double approval rejected (409)
        app2_r = await client.post(
            f"/api/v1/recovery/proposals/{prop_id}/approve",
            json={"proposal_version": 1},
            headers=headers_jwt,
        )
        assert app2_r.status_code == 409

        # 9. Detail endpoint includes immutable audit history
        det_r = await client.get(f"/api/v1/recovery/proposals/{prop_id}", headers=headers_jwt)
        assert det_r.status_code == 200
        actions = [a["action"] for a in det_r.json()["audit_history"]]
        assert "create" in actions
        assert "invalid_approval" in actions
        assert "approve" in actions

        # 10. Overview & Health confirm autonomous execution disabled
        ov_r = await client.get("/api/v1/recovery/overview")
        assert ov_r.status_code == 200
        assert "executed_actions_count" in ov_r.json()

        hl_r = await client.get("/api/v1/recovery/health")
        assert hl_r.status_code == 200
        assert hl_r.json()["autonomous_execution_enabled"] is False

    # Confirm zero RecoveryAction rows exist for this execution
    rec_cnt = int(
        (
            await db_session.execute(
                select(func.count(RecoveryAction.action_id)).where(
                    RecoveryAction.execution_id == sim.execution_id
                )
            )
        ).scalar_one()
    )
    assert rec_cnt == 0


@pytest.mark.asyncio
async def test_critical_blocked_reject_cancel_and_expired_proposals(
    db_session: AsyncSession,
) -> None:
    sim = await AgentService.run_simulation(
        SimulateExecutionRequest(
            scenario="success",
            seed=402,
            persist_to_db=True,
            publish_to_stream=False,
        ),
        db=db_session,
        producer=None,
    )
    # Create an infinite_loop RCA report -> maps to halt_and_enforce_step_limit (CRITICAL, blocked)
    rca_crit = RcaReport(
        report_id=uuid.uuid4(),
        execution_id=sim.execution_id,
        analysis_type="confirmed",
        rca_status="completed",
        failure_type="infinite_loop",
        severity="high",
        root_cause="Reasoning loop detected",
        evidence=[{"evidence_id": "ev_step_2"}],
        report_payload={"supporting_evidence_ids": ["ev_step_2"]},
        confidence=0.80,
        analysis_method="deterministic",
        llm_assisted=False,
    )
    db_session.add(rca_crit)
    await db_session.commit()

    from tests.conftest import create_authenticated_headers

    headers = await create_authenticated_headers("alice.sre@agentic.local", "ADMIN")
    rev_headers = await create_authenticated_headers("bob.rev@agentic.local", "REVIEWER")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # CRITICAL proposal is created as 'blocked' and cannot be approved (403)
        r_crit = await client.post(
            "/api/v1/recovery/proposals",
            json={"rca_report_id": str(rca_crit.report_id)},
            headers=headers,
        )
        assert r_crit.status_code == 201
        assert r_crit.json()["risk_level"] == "CRITICAL"
        assert r_crit.json()["proposal_status"] == "blocked"

        blk_app = await client.post(
            f"/api/v1/recovery/proposals/{r_crit.json()['proposal_id']}/approve",
            json={"proposal_version": 1},
            headers=rev_headers,
        )
        assert blk_app.status_code == 403

        # Create a predictive RCA -> LOW proposal -> test reject & cancel & expiration
        pred_rca = RcaReport(
            report_id=uuid.uuid4(),
            execution_id=sim.execution_id,
            analysis_type="predictive",
            checkpoint_policy="early_step_2",
            rca_status="provisional",
            failure_type="predicted_risk",
            severity="medium",
            root_cause="Provisional risk signal",
            evidence=[{"evidence_id": "ev_shadow_pred"}],
            report_payload={"supporting_evidence_ids": ["ev_shadow_pred"]},
            confidence=0.60,
            analysis_method="deterministic",
            llm_assisted=False,
        )
        db_session.add(pred_rca)
        await db_session.commit()

        r_pred = await client.post(
            "/api/v1/recovery/proposals",
            json={"rca_report_id": str(pred_rca.report_id)},
            headers=headers,
        )
        assert r_pred.status_code == 201
        pid = r_pred.json()["proposal_id"]

        # Reject with reason
        rej_r = await client.post(
            f"/api/v1/recovery/proposals/{pid}/reject",
            json={"proposal_version": 1, "decision_reason": "False positive risk"},
            headers=headers,
        )
        assert rej_r.status_code == 200
        assert rej_r.json()["proposal_status"] == "rejected"
        assert rej_r.json()["decision_reason"] == "False positive risk"

        # Create another pending proposal and force expiration
        r_exp = await client.post(
            "/api/v1/recovery/proposals",
            json={"rca_report_id": str(pred_rca.report_id)},
            headers=headers,
        )
        assert r_exp.status_code == 201
        pid2 = uuid.UUID(r_exp.json()["proposal_id"])
        await db_session.execute(
            update(RecoveryProposal)
            .where(RecoveryProposal.proposal_id == pid2)
            .values(expires_at=datetime.now(UTC) - timedelta(minutes=5))
        )
        await db_session.commit()

        exp_app = await client.post(
            f"/api/v1/recovery/proposals/{pid2}/approve",
            json={"proposal_version": 1},
            headers=rev_headers,
        )
        assert exp_app.status_code == 409

        # Cancel flow on a fresh proposal
        r_can = await client.post(
            "/api/v1/recovery/proposals",
            json={"rca_report_id": str(pred_rca.report_id)},
            headers=headers,
        )
        assert r_can.status_code == 201
        can_resp = await client.post(
            f"/api/v1/recovery/proposals/{r_can.json()['proposal_id']}/cancel",
            json={"proposal_version": 1, "decision_reason": "No longer needed"},
            headers=headers,
        )
        assert can_resp.status_code == 200
        assert can_resp.json()["proposal_status"] == "cancelled"
