"""PostgreSQL & Redis crash-consistency and mutation-ledger tests (Task 1.6.2.2)."""

from __future__ import annotations

import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.recovery import RecoveryAction
from app.db.models.simulator_mutation import SimulatorMutation
from app.db.session import AsyncSessionLocal
from app.main import app
from app.schemas.execution_schemas import SimulateExecutionRequest
from app.services.agents.agent_service import AgentService
from app.services.rca.rca_service import RcaService
from app.services.recovery.execution_service import RecoveryExecutionService
from app.services.recovery.simulator_state_store import PersistentSimulatorStateStore


async def _create_approved_proposal(
    client: AsyncClient,
    db_session: AsyncSession,
    seed: int,
    headers: dict[str, str],
    scenario: str = "tool_timeout",
) -> tuple[uuid.UUID, uuid.UUID]:
    """Simulate a failed execution, generate RCA, plan recovery, and approve a proposal."""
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
    eid = sim.execution_id
    rca = await RcaService.analyze_execution(eid, db=db_session, analysis_type="confirmed")
    assert rca is not None

    from tests.conftest import create_authenticated_headers

    op_hdrs = await create_authenticated_headers("crash.op@agentic.local", "OPERATOR")
    rev_hdrs = await create_authenticated_headers("crash.rev@agentic.local", "REVIEWER")
    cr = await client.post(
        "/api/v1/recovery/proposals",
        json={"rca_report_id": str(rca.report_id)},
        headers=op_hdrs,
    )
    assert cr.status_code in (200, 201), cr.text
    pid = uuid.UUID(cr.json()["proposal_id"])

    app_res = await client.post(
        f"/api/v1/recovery/proposals/{pid}/approve",
        json={"proposal_version": 1, "decision_reason": "Approved for crash-recovery test"},
        headers=rev_hdrs,
    )
    assert app_res.status_code == 200, app_res.text
    return eid, pid


@pytest.mark.asyncio
async def test_crash_points_a_b_c_d_and_reconciliation(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify atomic rollback before commit, durable ledger after commit, and reconciliation."""
    monkeypatch.setattr(settings, "recovery_execution_enabled", True)
    from tests.conftest import create_authenticated_headers

    headers = await create_authenticated_headers("sre.crash@agentic.local", "ADMIN")
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Crash Point A: before_mutation -> no mutation, safe_to_retry
        eid_a, pid_a = await _create_approved_proposal(client, db_session, 9101, headers)
        assert AsyncSessionLocal is not None
        async with AsyncSessionLocal() as crash_db_a:
            with pytest.raises(RuntimeError, match="point A"):
                await RecoveryExecutionService.execute_proposal(
                    pid_a,
                    "sre.crash",
                    crash_db_a,
                    idempotency_key=f"crash-a-{pid_a}",
                    crash_point="before_mutation",
                )
            await crash_db_a.rollback()

        async with AsyncSessionLocal() as verify_db_a:
            act_a = (
                await verify_db_a.execute(
                    select(RecoveryAction).where(RecoveryAction.proposal_id == pid_a)
                )
            ).scalar_one()
            muts_a = (
                (
                    await verify_db_a.execute(
                        select(SimulatorMutation).where(
                            SimulatorMutation.recovery_action_id == act_a.action_id
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(muts_a) == 0
            rec_a = await RecoveryExecutionService.reconcile_action(
                act_a.action_id, "reconciler", verify_db_a
            )
            assert rec_a.reconciliation_status == "safe_to_retry"

        # 2. Crash Point B: after state mutation, before commit -> both state & ledger roll back
        eid_b, pid_b = await _create_approved_proposal(client, db_session, 9102, headers)
        async with AsyncSessionLocal() as crash_db_b:
            with pytest.raises(RuntimeError, match="point B"):
                await RecoveryExecutionService.execute_proposal(
                    pid_b,
                    "sre.crash",
                    crash_db_b,
                    idempotency_key=f"crash-b-{pid_b}",
                    crash_point="before_commit",
                )
            await crash_db_b.rollback()

        async with AsyncSessionLocal() as verify_db_b:
            state_b = await PersistentSimulatorStateStore.get_or_init_state(eid_b, verify_db_b)
            assert state_b.state_version == 1
            act_b = (
                await verify_db_b.execute(
                    select(RecoveryAction).where(RecoveryAction.proposal_id == pid_b)
                )
            ).scalar_one()
            muts_b = (
                (
                    await verify_db_b.execute(
                        select(SimulatorMutation).where(
                            SimulatorMutation.recovery_action_id == act_b.action_id
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(muts_b) == 0
            rec_b = await RecoveryExecutionService.reconcile_action(
                act_b.action_id, "reconciler", verify_db_b
            )
            assert rec_b.reconciliation_status == "safe_to_retry"

        # 3. Crash Point C: after commit, before verification -> verification_pending
        eid_c, pid_c = await _create_approved_proposal(client, db_session, 9103, headers)
        async with AsyncSessionLocal() as crash_db_c:
            with pytest.raises(RuntimeError, match="point C"):
                await RecoveryExecutionService.execute_proposal(
                    pid_c,
                    "sre.crash",
                    crash_db_c,
                    idempotency_key=f"crash-c-{pid_c}",
                    crash_point="after_commit_before_verify",
                )

        async with AsyncSessionLocal() as verify_db_c:
            state_c = await PersistentSimulatorStateStore.get_or_init_state(eid_c, verify_db_c)
            assert state_c.state_version == 2
            act_c = (
                await verify_db_c.execute(
                    select(RecoveryAction).where(RecoveryAction.proposal_id == pid_c)
                )
            ).scalar_one()
            mut_c = (
                await verify_db_c.execute(
                    select(SimulatorMutation).where(
                        SimulatorMutation.recovery_action_id == act_c.action_id
                    )
                )
            ).scalar_one()
            assert mut_c.mutation_status == "committed"
            assert mut_c.pre_state_version == 1
            assert mut_c.post_state_version == 2
            rec_c = await RecoveryExecutionService.reconcile_action(
                act_c.action_id, "reconciler", verify_db_c
            )
            assert rec_c.reconciliation_status == "verification_pending"

        # 4. Crash Point D: after verification, before terminal action status -> already_committed_succeeded
        eid_d, pid_d = await _create_approved_proposal(client, db_session, 9104, headers)
        async with AsyncSessionLocal() as crash_db_d:
            with pytest.raises(RuntimeError, match="point D"):
                await RecoveryExecutionService.execute_proposal(
                    pid_d,
                    "sre.crash",
                    crash_db_d,
                    idempotency_key=f"crash-d-{pid_d}",
                    crash_point="after_verify_before_complete",
                )

        async with AsyncSessionLocal() as verify_db_d:
            act_d = (
                await verify_db_d.execute(
                    select(RecoveryAction).where(RecoveryAction.proposal_id == pid_d)
                )
            ).scalar_one()
            assert act_d.status == "running"
            rec_d = await RecoveryExecutionService.reconcile_action(
                act_d.action_id, "reconciler", verify_db_d
            )
            assert rec_d.reconciliation_status == "already_committed_succeeded"
            await verify_db_d.refresh(act_d)
            assert act_d.status == "succeeded"

            # Duplicate replay with different idempotency_key must not create a second mutation
            replay_res = await client.post(
                f"/api/v1/recovery/proposals/{pid_d}/execute",
                json={"idempotency_key": f"replay-{uuid.uuid4()}"},
                headers=headers,
            )
            assert replay_res.status_code == 200
            muts_d = (
                (
                    await verify_db_d.execute(
                        select(SimulatorMutation).where(SimulatorMutation.proposal_id == pid_d)
                    )
                )
                .scalars()
                .all()
            )
            assert len(muts_d) == 1


@pytest.mark.asyncio
async def test_rollback_ledger_crash_recovery_dry_run_and_health(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify rollback mutation ledger, crash points E/E2, dry-run isolation, and health metrics."""
    monkeypatch.setattr(settings, "recovery_execution_enabled", True)
    from tests.conftest import create_authenticated_headers

    headers = await create_authenticated_headers("sre.rollback@agentic.local", "ADMIN")
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        eid, pid = await _create_approved_proposal(
            client, db_session, 9105, headers, scenario="rate_limit"
        )

        # Dry-run must create zero SimulatorMutation or RecoveryExecutionAttempt rows
        dry_res = await client.post(
            f"/api/v1/recovery/proposals/{pid}/dry-run",
            json={},
            headers=headers,
        )
        assert dry_res.status_code == 200
        assert AsyncSessionLocal is not None
        async with AsyncSessionLocal() as check_db:
            dry_muts = (
                (
                    await check_db.execute(
                        select(SimulatorMutation).where(SimulatorMutation.proposal_id == pid)
                    )
                )
                .scalars()
                .all()
            )
            assert len(dry_muts) == 0

        # Execute normally
        exec_res = await client.post(
            f"/api/v1/recovery/proposals/{pid}/execute",
            json={"idempotency_key": f"exec-rb-{pid}"},
            headers=headers,
        )
        assert exec_res.status_code == 200
        aid = uuid.UUID(exec_res.json()["action_id"])

        # Approve rollback
        rb_app_res = await client.post(
            f"/api/v1/recovery/executions/{aid}/approve-rollback",
            json={"reason": "Test rollback ledger"},
            headers=headers,
        )
        assert rb_app_res.status_code == 200

        # Crash Point E: during_rollback_before_commit -> rolls back cleanly
        async with AsyncSessionLocal() as crash_db_e:
            with pytest.raises(RuntimeError, match="point E:"):
                await RecoveryExecutionService.rollback_execution(
                    aid,
                    "sre.rollback",
                    "Crash before rollback commit",
                    crash_db_e,
                    crash_point="during_rollback_before_commit",
                )
            await crash_db_e.rollback()

        # Crash Point E2: after_rollback_commit_before_action -> reconcile returns already_reversed
        async with AsyncSessionLocal() as crash_db_e2:
            with pytest.raises(RuntimeError, match="point E2:"):
                await RecoveryExecutionService.rollback_execution(
                    aid,
                    "sre.rollback",
                    "Crash after rollback commit",
                    crash_db_e2,
                    crash_point="after_rollback_commit_before_action",
                )

        async with AsyncSessionLocal() as verify_db:
            muts = (
                (
                    await verify_db.execute(
                        select(SimulatorMutation)
                        .where(SimulatorMutation.recovery_action_id == aid)
                        .order_by(SimulatorMutation.created_at.asc())
                    )
                )
                .scalars()
                .all()
            )
            assert len(muts) == 2
            orig_mut, rb_mut = muts[0], muts[1]
            assert orig_mut.mutation_status == "reversed"
            assert orig_mut.reversed_by_mutation_id == rb_mut.mutation_id
            assert orig_mut.reversed_at is not None
            assert rb_mut.mutation_type == "rollback_restore"
            assert rb_mut.mutation_status == "committed"

            rec_rb = await RecoveryExecutionService.reconcile_action(aid, "reconciler", verify_db)
            assert rec_rb.reconciliation_status == "already_reversed"
            act = await verify_db.get(RecoveryAction, aid)
            assert act is not None
            assert act.status == "rolled_back"

        # Health endpoint exposes mutation ledger metrics
        health_res = await client.get("/api/v1/recovery/execution/health")
        assert health_res.status_code == 200
        h = health_res.json()
        assert h["mutation_ledger_healthy"] is True
        assert h["total_mutations"] >= 2
        assert h["reversed_mutations"] >= 1
        assert h["committed_mutations"] >= 1
        assert h["autonomous_execution_enabled"] is False
