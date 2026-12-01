"""Failure-injection & reliability integration tests for Task 1.6.2.1."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.recovery import RecoveryAction
from app.db.models.recovery_approval import RecoveryApproval
from app.db.models.simulator_state import SimulatorState
from app.db.session import AsyncSessionLocal
from app.main import app
from app.schemas.execution_schemas import SimulateExecutionRequest
from app.services.agents.agent_service import AgentService
from app.services.rca.rca_service import RcaService
from app.services.recovery.execution_service import RecoveryExecutionService
from app.services.recovery.simulator_state_store import PersistentSimulatorStateStore


@pytest.mark.asyncio
async def test_persistent_simulator_state_version_conflict_and_expiration(
    db_session: AsyncSession,
) -> None:
    sim = await AgentService.run_simulation(
        SimulateExecutionRequest(scenario="success", seed=801, persist_to_db=True, publish_to_stream=False),
        db=db_session,
        producer=None,
    )
    eid = sim.execution_id

    row = await PersistentSimulatorStateStore.get_or_init_state(eid, db_session)
    assert row.state_version == 1

    # Commit mutation v1 -> v2
    sb1 = PersistentSimulatorStateStore.to_sandbox(row)
    sb1.cooldowns[str(eid)] = {
        "cooldown_seconds": 30,
        "expires_at": (datetime.now(UTC) + timedelta(seconds=30)).isoformat(),
    }
    pre_v, post_v = await PersistentSimulatorStateStore.commit_sandbox_mutation(eid, 1, sb1, db_session)
    await db_session.commit()
    assert (pre_v, post_v) == (1, 2)

    # Stale expected_version=1 must fail with 409 Conflict (no last-write-wins)
    with pytest.raises(HTTPException) as exc_info:
        await PersistentSimulatorStateStore.commit_sandbox_mutation(eid, 1, sb1, db_session)
    assert exc_info.value.status_code == 409
    await db_session.rollback()

    # Fresh session observes persisted v2 state (survives restart)
    assert AsyncSessionLocal is not None
    async with AsyncSessionLocal() as fresh_db:
        fresh_row = await PersistentSimulatorStateStore.get_or_init_state(eid, fresh_db)
        assert fresh_row.state_version == 2
        assert fresh_row.cooldowns.get("cooldown_seconds") == 30

        # Expired cooldown is pruned automatically on read
        fresh_row.cooldowns = {
            "cooldown_seconds": 5,
            "expires_at": (datetime.now(UTC) - timedelta(seconds=5)).isoformat(),
        }
        await fresh_db.commit()

    async with AsyncSessionLocal() as fresh_db2:
        pruned_row = await PersistentSimulatorStateStore.get_or_init_state(eid, fresh_db2)
        assert pruned_row.cooldowns == {}


@pytest.mark.asyncio
async def test_immutable_approval_binding_concurrent_exec_rollback_auth_and_reconcile(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "recovery_execution_enabled", True)
    from tests.conftest import create_authenticated_headers

    headers = await create_authenticated_headers("alice.sre@agentic.local", "ADMIN")
    rev_headers = await create_authenticated_headers("rev.sre@agentic.local", "REVIEWER")
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        sim = await AgentService.run_simulation(
            SimulateExecutionRequest(scenario="rate_limit", seed=802, persist_to_db=True, publish_to_stream=False),
            db=db_session,
            producer=None,
        )
        rca = await RcaService.analyze_execution(sim.execution_id, db=db_session, analysis_type="confirmed")
        assert rca is not None
        cr = await client.post("/api/v1/recovery/proposals", json={"rca_report_id": str(rca.report_id)}, headers=headers)
        prop_id = uuid.UUID(cr.json()["proposal_id"])
        ap = await client.post(
            f"/api/v1/recovery/proposals/{prop_id}/approve",
            json={"proposal_version": 1, "decision_reason": "Approved"},
            headers=rev_headers,
        )
        assert ap.status_code == 200

        # 1. Invalidated RecoveryApproval blocks execution (403) even when proposal_status=='approved'
        await db_session.execute(
            update(RecoveryApproval)
            .where(RecoveryApproval.proposal_id == prop_id)
            .values(is_valid=False, invalidated_reason="Test invalidation")
        )
        await db_session.commit()
        r_inv = await client.post(f"/api/v1/recovery/proposals/{prop_id}/execute", json={}, headers=headers)
        assert r_inv.status_code == 403

        # Restore approval validity
        await db_session.execute(
            update(RecoveryApproval)
            .where(RecoveryApproval.proposal_id == prop_id)
            .values(is_valid=True, invalidated_reason=None)
        )
        await db_session.commit()

        # 2. Concurrent execution requests across two DB sessions
        assert AsyncSessionLocal is not None
        idem_shared = f"idem-conc-{uuid.uuid4().hex[:8]}"

        async def _run_in_session() -> str:
            async with AsyncSessionLocal() as s:
                res = await RecoveryExecutionService.execute_proposal(
                    proposal_id=prop_id,
                    reviewer_id="alice.sre",
                    db=s,
                    idempotency_key=idem_shared,
                )
                return str(res.action_id)

        r1, r2 = await asyncio.gather(_run_in_session(), _run_in_session(), return_exceptions=True)
        successes = [r for r in (r1, r2) if isinstance(r, str)]
        conflicts = [
            r for r in (r1, r2) if isinstance(r, HTTPException) and r.status_code == 409
        ]
        assert len(successes) >= 1
        assert len(successes) + len(conflicts) == 2
        if len(successes) == 2:
            assert successes[0] == successes[1]
        aid1 = successes[0]

        # 3. Rollback without distinct rollback approval -> 403 Forbidden
        rb_no_auth = await client.post(
            f"/api/v1/recovery/executions/{aid1}/rollback",
            json={"reason": "missing approval"},
            headers=headers,
        )
        assert rb_no_auth.status_code == 403

        # 4. Approve rollback, then simulate newer state mutation -> 409 state_version conflict
        rb_app = await client.post(
            f"/api/v1/recovery/executions/{aid1}/approve-rollback",
            json={"reason": "Approved"},
            headers=headers,
        )
        assert rb_app.status_code == 200
        await db_session.execute(
            update(SimulatorState)
            .where(SimulatorState.execution_id == sim.execution_id)
            .values(state_version=99)
        )
        await db_session.commit()
        rb_conflict = await client.post(
            f"/api/v1/recovery/executions/{aid1}/rollback",
            json={"reason": "conflict test"},
            headers=headers,
        )
        assert rb_conflict.status_code == 409

        # 5. Reconciliation & cancellation tests
        # Interrupted running action without post_state_version -> requires_manual_intervention
        interrupted_action = RecoveryAction(
            action_id=uuid.uuid4(),
            execution_id=sim.execution_id,
            proposal_id=prop_id,
            proposal_version=1,
            strategy_type="apply_cooldown_and_reduce_rate",
            status="running",
            preconditions={},
            is_dry_run=True,  # avoid active_proposal unique constraint for test setup
        )
        db_session.add(interrupted_action)
        await db_session.commit()

        rec_r = await client.post(
            f"/api/v1/recovery/executions/{interrupted_action.action_id}/reconcile",
            headers=headers,
        )
        assert rec_r.status_code == 200
        assert rec_r.json()["reconciliation_status"] == "requires_manual_intervention"

        # Queued action cancellation
        queued_action = RecoveryAction(
            action_id=uuid.uuid4(),
            execution_id=sim.execution_id,
            proposal_id=prop_id,
            proposal_version=1,
            strategy_type="retry_bounded_backoff",
            status="queued",
            preconditions={},
            is_dry_run=True,
        )
        db_session.add(queued_action)
        await db_session.commit()
        can_r = await client.post(
            f"/api/v1/recovery/executions/{queued_action.action_id}/cancel",
            headers=headers,
        )
        assert can_r.status_code == 200
        assert can_r.json()["status"] == "cancelled"

        # Health endpoint reports persistent state & observability counts
        hl_r = await client.get("/api/v1/recovery/execution/health")
        assert hl_r.status_code == 200
        assert hl_r.json()["persistent_state_healthy"] is True
        assert hl_r.json()["autonomous_execution_enabled"] is False
