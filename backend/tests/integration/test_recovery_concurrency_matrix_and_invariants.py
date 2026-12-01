"""Multi-Worker Concurrency, Kill-Switch, Invariants & Failure Matrix Tests (Task 1.6.2.3)."""

from __future__ import annotations

import asyncio
import uuid

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.recovery_approval import RecoveryApproval
from app.db.models.simulator_mutation import SimulatorMutation
from app.db.session import AsyncSessionLocal
from app.main import app
from app.schemas.execution_schemas import SimulateExecutionRequest
from app.services.agents.agent_service import AgentService
from app.services.rca.rca_service import RcaService
from app.services.recovery.execution_adapters import RecoveryAdapterRegistry
from app.services.recovery.execution_service import RecoveryExecutionService
from app.services.recovery.ledger_invariants import MutationLedgerInvariantChecker
from app.services.recovery.simulator_state_store import PersistentSimulatorStateStore


async def _setup_approved_proposal(
    client: AsyncClient,
    db_session: AsyncSession,
    scenario: str,
    seed: int,
    headers: dict[str, str],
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
    from tests.conftest import create_authenticated_headers

    op_hdrs = await create_authenticated_headers("conc.op@agentic.local", "OPERATOR")
    rev_hdrs = await create_authenticated_headers("conc.rev@agentic.local", "REVIEWER")
    pr = await client.post(
        "/api/v1/recovery/proposals",
        json={"rca_report_id": str(rca.report_id)},
        headers=op_hdrs,
    )
    assert pr.status_code in (200, 201), pr.text
    pid = uuid.UUID(pr.json()["proposal_id"])
    ap = await client.post(
        f"/api/v1/recovery/proposals/{pid}/approve",
        json={"proposal_version": 1, "decision_reason": "Concurrency/Matrix test"},
        headers=rev_hdrs,
    )
    assert ap.status_code == 200, ap.text
    return sim.execution_id, pid


@pytest.mark.asyncio
async def test_multi_worker_concurrency_reconcile_and_rollback_conflicts(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Validate duplicate execution, concurrent reconcile, concurrent rollback, and stale-version conflict."""
    monkeypatch.setattr(settings, "recovery_execution_enabled", True)
    from tests.conftest import create_authenticated_headers

    headers = await create_authenticated_headers("sre.concurrent@agentic.local", "ADMIN")
    transport = ASGITransport(app=app)
    assert AsyncSessionLocal is not None

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        eid, pid = await _setup_approved_proposal(client, db_session, "rate_limit", 9401, headers)

        # A. Concurrent duplicate execution across 2 independent sessions
        shared_idem = f"conc-exec-{pid}"

        async def _exec_worker() -> uuid.UUID:
            async with AsyncSessionLocal() as s:
                res = await RecoveryExecutionService.execute_proposal(
                    pid, "sre.concurrent", s, idempotency_key=shared_idem
                )
                return res.action_id

        r1, r2 = await asyncio.gather(_exec_worker(), _exec_worker(), return_exceptions=True)
        action_ids = [r for r in (r1, r2) if isinstance(r, uuid.UUID)]
        assert len(action_ids) >= 1
        if len(action_ids) == 2:
            assert action_ids[0] == action_ids[1]
        aid = action_ids[0]

        # C. Concurrent reconciliation creates zero duplicate mutations
        async def _reconcile_worker() -> str:
            async with AsyncSessionLocal() as s:
                res = await RecoveryExecutionService.reconcile_action(aid, "reconciler", s)
                return res.reconciliation_status

        rec1, rec2 = await asyncio.gather(_reconcile_worker(), _reconcile_worker())
        assert rec1 == "already_committed_succeeded"
        assert rec2 == "already_committed_succeeded"

        # D. Concurrent rollback: only 1 rollback mutation commits
        ap_rb = await client.post(
            f"/api/v1/recovery/executions/{aid}/approve-rollback",
            json={"reason": "Concurrent rollback test"},
            headers=headers,
        )
        assert ap_rb.status_code == 200

        async def _rb_worker() -> str:
            async with AsyncSessionLocal() as s:
                res = await RecoveryExecutionService.rollback_execution(
                    aid, "sre.concurrent", "Concurrent RB", s
                )
                return res.status

        rb1, rb2 = await asyncio.gather(_rb_worker(), _rb_worker(), return_exceptions=True)
        successes = [x for x in (rb1, rb2) if x == "rolled_back"]
        conflicts = [x for x in (rb1, rb2) if isinstance(x, HTTPException) and x.status_code == 409]
        assert len(successes) == 1, f"rb1={rb1!r}, rb2={rb2!r}"
        assert len(conflicts) == 1, f"rb1={rb1!r}, rb2={rb2!r}"

        # B. Stale state_version prevents lost updates (409 Conflict)
        async with AsyncSessionLocal() as s_stale:
            row = await PersistentSimulatorStateStore.get_or_init_state(eid, s_stale)
            sb = PersistentSimulatorStateStore.to_sandbox(row)
            with pytest.raises(HTTPException) as exc:
                await PersistentSimulatorStateStore.commit_sandbox_mutation(
                    eid, row.state_version - 1, sb, s_stale
                )
            assert exc.value.status_code == 409

        # Invariant check passes with 0 violations
        async with AsyncSessionLocal() as inv_db:
            report = await MutationLedgerInvariantChecker.check_all(inv_db, execution_id=eid)
            assert report.passed, f"Invariant violations: {report.violations}"
            muts = (
                (
                    await inv_db.execute(
                        select(SimulatorMutation).where(SimulatorMutation.recovery_action_id == aid)
                    )
                )
                .scalars()
                .all()
            )
            assert len(muts) == 2


@pytest.mark.asyncio
async def test_kill_switch_cancellation_and_approval_race(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Validate kill-switch boundaries, approval invalidation race, and unsafe rollback blocking."""
    from tests.conftest import create_authenticated_headers

    headers = await create_authenticated_headers("sre.killswitch@agentic.local", "ADMIN")
    transport = ASGITransport(app=app)
    assert AsyncSessionLocal is not None

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        monkeypatch.setattr(settings, "recovery_execution_enabled", False)
        eid, pid = await _setup_approved_proposal(client, db_session, "rate_limit", 9402, headers)

        # Disabled before API request -> 403, 0 mutations
        r_off = await client.post(
            f"/api/v1/recovery/proposals/{pid}/execute",
            json={},
            headers=headers,
        )
        assert r_off.status_code == 403

        # Approval invalidation race -> 403 even with kill switch enabled
        monkeypatch.setattr(settings, "recovery_execution_enabled", True)
        await db_session.execute(
            update(RecoveryApproval)
            .where(RecoveryApproval.proposal_id == pid)
            .values(is_valid=False, invalidated_reason="Race invalidation")
        )
        await db_session.commit()
        r_race = await client.post(
            f"/api/v1/recovery/proposals/{pid}/execute",
            json={},
            headers=headers,
        )
        assert r_race.status_code == 403

        # Re-validate approval, execute, then bump state_version to block unsafe rollback
        await db_session.execute(
            update(RecoveryApproval)
            .where(RecoveryApproval.proposal_id == pid)
            .values(is_valid=True, invalidated_reason=None)
        )
        await db_session.commit()
        r_ok = await client.post(
            f"/api/v1/recovery/proposals/{pid}/execute",
            json={"idempotency_key": f"ks-ok-{pid}"},
            headers=headers,
        )
        assert r_ok.status_code == 200
        aid = uuid.UUID(r_ok.json()["action_id"])
        await client.post(
            f"/api/v1/recovery/executions/{aid}/approve-rollback",
            json={"reason": "Unsafe rollback check"},
            headers=headers,
        )

        async with AsyncSessionLocal() as bump_db:
            st = await PersistentSimulatorStateStore.get_or_init_state(eid, bump_db)
            sb = PersistentSimulatorStateStore.to_sandbox(st)
            await PersistentSimulatorStateStore.commit_sandbox_mutation(
                eid, st.state_version, sb, bump_db
            )
            await bump_db.commit()

        r_unsafe_rb = await client.post(
            f"/api/v1/recovery/executions/{aid}/rollback",
            json={"reason": "Should be blocked by newer state_version"},
            headers=headers,
        )
        assert r_unsafe_rb.status_code == 409


@pytest.mark.asyncio
async def test_end_to_end_failure_scenario_matrix(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Run representative failure scenarios through Simulation -> RCA -> Proposal -> Support check."""
    monkeypatch.setattr(settings, "recovery_execution_enabled", True)
    from tests.conftest import create_authenticated_headers

    headers = await create_authenticated_headers("sre.matrix@agentic.local", "ADMIN")
    transport = ASGITransport(app=app)
    scenarios = [
        "tool_timeout",
        "api_failure",
        "rate_limit",
        "high_latency",
        "repeated_tool_failures",
        "partial_failure",
    ]
    observed: list[dict[str, object]] = []

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        for idx, scenario in enumerate(scenarios):
            sim = await AgentService.run_simulation(
                SimulateExecutionRequest(
                    scenario=scenario,
                    seed=9500 + idx,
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
            assert pr.status_code in (200, 201), f"{scenario}: {pr.text}"
            prop = pr.json()
            adapter = RecoveryAdapterRegistry.get(prop["strategy_id"])
            observed.append(
                {
                    "scenario": scenario,
                    "rca_category": rca.failure_type,
                    "strategy_id": prop["strategy_id"],
                    "risk_level": prop["risk_level"],
                    "supported": adapter is not None,
                    "reversible": adapter.reversible if adapter else False,
                }
            )

    assert len(observed) == len(scenarios)
    assert all(item["strategy_id"] for item in observed)
