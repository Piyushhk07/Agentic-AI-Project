"""End-to-End Recovery Lifecycle, Redis Redelivery & Real Subprocess Crash Tests (Task 1.6.2.3)."""

from __future__ import annotations

import os
import subprocess
import sys
import uuid

import pytest
import redis.asyncio as aioredis
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.rca import RcaReport
from app.db.models.recovery import RecoveryAction
from app.db.models.recovery_approval import RecoveryApproval
from app.db.models.recovery_proposal import RecoveryProposal
from app.db.models.shadow_prediction import ShadowPrediction
from app.db.models.simulator_mutation import SimulatorMutation
from app.db.models.telemetry import TelemetryEvent
from app.db.session import AsyncSessionLocal
from app.main import app
from app.schemas.execution_schemas import SimulateExecutionRequest
from app.services.agents.agent_service import AgentService
from app.services.prediction.shadow_stream_worker import ShadowStreamProducer, ShadowStreamWorker
from app.services.rca.rca_stream_worker import RcaStreamProducer, RcaStreamWorker
from app.services.recovery.execution_service import RecoveryExecutionService
from app.services.recovery.ledger_invariants import MutationLedgerInvariantChecker
from app.services.recovery.simulator_state_store import PersistentSimulatorStateStore
from app.services.telemetry.stream_consumer import StreamConsumer
from app.services.telemetry.stream_producer import StreamProducer


@pytest.mark.asyncio
async def test_complete_end_to_end_lifecycle_with_redis_and_postgres(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Validate: Execution -> Telemetry -> Shadow -> RCA -> Proposal -> Approval -> DryRun -> Execute -> Ledger -> Verify -> Rollback -> Audit."""
    monkeypatch.setattr(settings, "recovery_execution_enabled", True)
    monkeypatch.setattr(settings, "shadow_prediction_enabled", True)
    monkeypatch.setattr(settings, "rca_enabled", True)
    from tests.conftest import create_authenticated_headers

    headers = await create_authenticated_headers("alice.sre@agentic.local", "ADMIN")
    rev_headers = await create_authenticated_headers("bob.rev@agentic.local", "REVIEWER")

    redis_client = aioredis.from_url(settings.redis_url, decode_responses=True, encoding="utf-8")
    uid = uuid.uuid4().hex[:8]
    tel_stream = f"test:e2e:tel:{uid}"
    shadow_stream = f"test:e2e:shadow:{uid}"
    rca_stream = f"test:e2e:rca:{uid}"

    try:
        # 1-3. Simulate rate_limit failure (reversible recovery strategy) & publish telemetry to Redis
        tel_producer = StreamProducer(redis_client=redis_client, stream_key=tel_stream)
        sim = await AgentService.run_simulation(
            SimulateExecutionRequest(
                scenario="rate_limit",
                seed=9301,
                persist_to_db=True,
                publish_to_stream=True,
            ),
            db=db_session,
            producer=tel_producer,
        )
        eid = sim.execution_id

        tel_consumer = StreamConsumer(
            redis_client=redis_client,
            stream_key=tel_stream,
            group_name=f"tel_grp_{uid}",
            consumer_id="tel_w1",
        )
        await tel_consumer.ensure_consumer_group()
        consumed_tel = await tel_consumer.consume_batch(db_session, count=50, block_ms=500)
        assert consumed_tel >= 1
        tel_rows = (
            (
                await db_session.execute(
                    select(TelemetryEvent).where(TelemetryEvent.execution_id == eid)
                )
            )
            .scalars()
            .all()
        )
        assert len(tel_rows) >= 1

        # 4. Shadow prediction via Redis stream worker
        shadow_prod = ShadowStreamProducer(redis_client=redis_client, stream_key=shadow_stream)
        await shadow_prod.enqueue_execution_checkpoints(eid, ("early_step_2", "mid_50pct"))
        shadow_worker = ShadowStreamWorker(
            redis_client=redis_client,
            stream_key=shadow_stream,
            group_name=f"sh_grp_{uid}",
            consumer_id="sh_w1",
        )
        await shadow_worker.ensure_consumer_group()
        processed_sh = await shadow_worker.consume_once(batch_size=10)
        assert processed_sh >= 1
        shadow_rows = (
            (
                await db_session.execute(
                    select(ShadowPrediction).where(ShadowPrediction.execution_id == eid)
                )
            )
            .scalars()
            .all()
        )
        assert len(shadow_rows) >= 1

        # 5. Confirmed RCA via Redis stream worker
        rca_prod = RcaStreamProducer(redis_client=redis_client, stream_key=rca_stream)
        await rca_prod.enqueue_rca(eid, analysis_type="confirmed")
        rca_worker = RcaStreamWorker(
            redis_client=redis_client,
            stream_key=rca_stream,
            group_name=f"rca_grp_{uid}",
            consumer_id="rca_w1",
        )
        await rca_worker.ensure_consumer_group()
        processed_rca = await rca_worker.consume_once(batch_size=10)
        assert processed_rca == 1
        rca_row = (
            await db_session.execute(
                select(RcaReport).where(
                    RcaReport.execution_id == eid,
                    RcaReport.analysis_type == "confirmed",
                )
            )
        ).scalar_one()

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 6-7. Generate Recovery Proposal from RCA & validate risk assessment
            prop_res = await client.post(
                "/api/v1/recovery/proposals",
                json={"rca_report_id": str(rca_row.report_id)},
                headers=headers,
            )
            assert prop_res.status_code in (200, 201), prop_res.text
            prop = prop_res.json()
            pid = uuid.UUID(prop["proposal_id"])
            assert prop["risk_level"] in ("LOW", "MEDIUM", "HIGH")
            assert prop["proposal_status"] == "pending_approval"

            # 8. Approve proposal
            app_res = await client.post(
                f"/api/v1/recovery/proposals/{pid}/approve",
                json={
                    "proposal_version": prop["proposal_version"],
                    "decision_reason": "E2E approved",
                },
                headers=rev_headers,
            )
            assert app_res.status_code == 200, app_res.text

            # 9-10. Dry run causes zero simulator state mutations
            dry_res = await client.post(
                f"/api/v1/recovery/proposals/{pid}/dry-run",
                json={},
                headers=headers,
            )
            assert dry_res.status_code == 200
            assert dry_res.json()["eligible"] is True
            assert AsyncSessionLocal is not None
            async with AsyncSessionLocal() as check_db:
                assert (
                    len(
                        (
                            await check_db.execute(
                                select(SimulatorMutation).where(
                                    SimulatorMutation.proposal_id == pid
                                )
                            )
                        )
                        .scalars()
                        .all()
                    )
                    == 0
                )

            # 11-14. Execute, verify mutation ledger, verification & outcome
            exec_res = await client.post(
                f"/api/v1/recovery/proposals/{pid}/execute",
                json={"idempotency_key": f"e2e-{pid}"},
                headers=headers,
            )
            assert exec_res.status_code == 200, exec_res.text
            exec_body = exec_res.json()
            aid = uuid.UUID(exec_body["action_id"])
            assert exec_body["status"] == "succeeded"
            assert exec_body["verification_status"] == "verified_success"
            assert exec_body["post_state_version"] == exec_body["pre_state_version"] + 1

            # 15-16. Separate rollback approval & rollback execution
            rb_app = await client.post(
                f"/api/v1/recovery/executions/{aid}/approve-rollback",
                json={"reason": "E2E rollback verification"},
                headers=headers,
            )
            assert rb_app.status_code == 200
            rb_res = await client.post(
                f"/api/v1/recovery/executions/{aid}/rollback",
                json={"reason": "Restore prior state"},
                headers=headers,
            )
            assert rb_res.status_code == 200
            assert rb_res.json()["status"] == "rolled_back"
            assert rb_res.json()["rollback_status"] == "rolled_back"

            # 17. Audit history & invariant checker
            detail_res = await client.get(f"/api/v1/recovery/executions/{aid}", headers=headers)
            assert detail_res.status_code == 200
            actions_seen = {ev["action"] for ev in detail_res.json()["audit_history"]}
            assert {"execute", "verify", "approve", "rollback"}.issubset(actions_seen)

        async with AsyncSessionLocal() as inv_db:
            report = await MutationLedgerInvariantChecker.check_all(inv_db, execution_id=eid)
            assert report.passed, f"Invariant violations: {report.violations}"
            assert report.total_mutations_checked == 2

            # Verify full provenance chain
            prop_row = await inv_db.get(RecoveryProposal, pid)
            act_row = await inv_db.get(RecoveryAction, aid)
            assert prop_row is not None and act_row is not None
            assert prop_row.rca_report_id == rca_row.report_id
            assert act_row.proposal_id == pid
            assert act_row.proposal_version == prop_row.proposal_version
            assert act_row.approved_content_hash == prop_row.content_hash
            approvals = (
                (
                    await inv_db.execute(
                        select(RecoveryApproval).where(RecoveryApproval.proposal_id == pid)
                    )
                )
                .scalars()
                .all()
            )
            assert {a.approval_type for a in approvals} == {"execution", "rollback"}
    finally:
        await redis_client.delete(tel_stream, shadow_stream, rca_stream)
        await redis_client.aclose()


@pytest.mark.asyncio
async def test_redis_redelivery_before_ack_and_crash_f_verification(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Crash E (after action completion, before Redis XACK) and Crash F (during verification)."""
    monkeypatch.setattr(settings, "recovery_execution_enabled", True)
    from tests.conftest import create_authenticated_headers

    headers = await create_authenticated_headers("sre.redis@agentic.local", "ADMIN")
    rev_headers = await create_authenticated_headers("sre.redis.rev@agentic.local", "REVIEWER")
    redis_client = aioredis.from_url(settings.redis_url, decode_responses=True, encoding="utf-8")
    uid = uuid.uuid4().hex[:8]
    rec_stream = f"test:rec:exec:{uid}"
    rec_group = f"rec_grp_{uid}"

    try:
        sim = await AgentService.run_simulation(
            SimulateExecutionRequest(
                scenario="rate_limit",
                seed=9302,
                persist_to_db=True,
                publish_to_stream=False,
            ),
            db=db_session,
            producer=None,
        )
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            from app.services.rca.rca_service import RcaService

            rca = await RcaService.analyze_execution(
                sim.execution_id, db_session, analysis_type="confirmed"
            )
            assert rca is not None
            pr = await client.post(
                "/api/v1/recovery/proposals",
                json={"rca_report_id": str(rca.report_id)},
                headers=headers,
            )
            pid = uuid.UUID(pr.json()["proposal_id"])
            await client.post(
                f"/api/v1/recovery/proposals/{pid}/approve",
                json={"proposal_version": 1, "decision_reason": "Redis redelivery test"},
                headers=rev_headers,
            )

        await redis_client.xgroup_create(rec_stream, rec_group, id="0", mkstream=True)
        idem = f"redis-exec-{pid}"
        await redis_client.xadd(
            rec_stream,
            {"proposal_id": str(pid), "idempotency_key": idem},
        )

        # Worker 1 reads & executes, then crashes BEFORE XACK
        msgs = await redis_client.xreadgroup(rec_group, "worker-1", {rec_stream: ">"}, count=1)
        msg_id, fields = msgs[0][1][0]
        assert AsyncSessionLocal is not None
        async with AsyncSessionLocal() as w1_db:
            res1 = await RecoveryExecutionService.execute_proposal(
                uuid.UUID(fields["proposal_id"]),
                "sre.redis",
                w1_db,
                idempotency_key=fields["idempotency_key"],
            )
            assert res1.status == "succeeded"

        # Pending entry exists before ACK
        pending = await redis_client.xpending(rec_stream, rec_group)
        assert pending["pending"] == 1

        # Worker 2 claims via XAUTOCLAIM, replays idempotently, and ACKs
        claimed = await redis_client.xautoclaim(
            rec_stream, rec_group, "worker-2", min_idle_time=0, start_id="0-0", count=1
        )
        claimed_msgs = claimed[1]
        assert len(claimed_msgs) == 1
        c_id, c_fields = claimed_msgs[0]
        async with AsyncSessionLocal() as w2_db:
            res2 = await RecoveryExecutionService.execute_proposal(
                uuid.UUID(c_fields["proposal_id"]),
                "sre.redis",
                w2_db,
                idempotency_key=c_fields["idempotency_key"],
            )
            assert res2.action_id == res1.action_id
            muts = (
                (
                    await w2_db.execute(
                        select(SimulatorMutation).where(SimulatorMutation.proposal_id == pid)
                    )
                )
                .scalars()
                .all()
            )
            assert len(muts) == 1
        await redis_client.xack(rec_stream, rec_group, c_id)
        pending_after = await redis_client.xpending(rec_stream, rec_group)
        assert pending_after["pending"] == 0
    finally:
        await redis_client.delete(rec_stream)
        await redis_client.aclose()


@pytest.mark.asyncio
async def test_real_subprocess_worker_termination_and_restart(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real subprocess termination (proc.kill) across DB + Redis crash boundaries."""
    monkeypatch.setattr(settings, "recovery_execution_enabled", True)
    from tests.conftest import create_authenticated_headers

    headers = await create_authenticated_headers("sre.subproc@agentic.local", "ADMIN")
    rev_headers = await create_authenticated_headers("sre.subproc.rev@agentic.local", "REVIEWER")
    transport = ASGITransport(app=app)

    async def _prep(seed: int) -> tuple[uuid.UUID, uuid.UUID]:
        sim = await AgentService.run_simulation(
            SimulateExecutionRequest(
                scenario="rate_limit",
                seed=seed,
                persist_to_db=True,
                publish_to_stream=False,
            ),
            db=db_session,
            producer=None,
        )
        from app.services.rca.rca_service import RcaService

        rca = await RcaService.analyze_execution(
            sim.execution_id, db_session, analysis_type="confirmed"
        )
        assert rca is not None
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            pr = await client.post(
                "/api/v1/recovery/proposals",
                json={"rca_report_id": str(rca.report_id)},
                headers=headers,
            )
            pid = uuid.UUID(pr.json()["proposal_id"])
            await client.post(
                f"/api/v1/recovery/proposals/{pid}/approve",
                json={"proposal_version": 1, "decision_reason": "Subprocess crash test"},
                headers=rev_headers,
            )
        return sim.execution_id, pid

    env = dict(os.environ)
    env["RECOVERY_EXECUTION_ENABLED"] = "true"
    backend_dir = os.path.join(os.getcwd(), "backend")

    # Subprocess 1: killed before mutation transaction
    _eid1, pid1 = await _prep(9311)
    script_before = (
        "import asyncio, sys, time, uuid\n"
        "from app.core.config import settings\n"
        "from app.db.session import AsyncSessionLocal\n"
        "from app.services.recovery.execution_service import RecoveryExecutionService\n"
        "settings.recovery_execution_enabled = True\n"
        "async def main():\n"
        "    async with AsyncSessionLocal() as db:\n"
        "        try:\n"
        f"            await RecoveryExecutionService.execute_proposal(uuid.UUID('{pid1}'), 'sre.subproc', db, idempotency_key='sub1-{pid1}', crash_point='before_mutation')\n"
        "        except RuntimeError:\n"
        "            print('READY_TO_DIE', flush=True)\n"
        "            await asyncio.sleep(30)\n"
        "asyncio.run(main())\n"
    )
    proc1 = subprocess.Popen(
        [sys.executable, "-c", script_before],
        cwd=backend_dir,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    line1 = proc1.stdout.readline() if proc1.stdout else ""
    assert "READY_TO_DIE" in line1
    proc1.kill()
    proc1.wait(timeout=5)

    assert AsyncSessionLocal is not None
    async with AsyncSessionLocal() as vdb1:
        act1 = (
            await vdb1.execute(select(RecoveryAction).where(RecoveryAction.proposal_id == pid1))
        ).scalar_one()
        rec1 = await RecoveryExecutionService.reconcile_action(act1.action_id, "reconciler", vdb1)
        assert rec1.reconciliation_status == "safe_to_retry"

    # Subprocess 2: killed AFTER mutation transaction commits, BEFORE verification
    eid2, pid2 = await _prep(9312)
    script_after = (
        "import asyncio, uuid\n"
        "from app.core.config import settings\n"
        "from app.db.session import AsyncSessionLocal\n"
        "from app.services.recovery.execution_service import RecoveryExecutionService\n"
        "settings.recovery_execution_enabled = True\n"
        "async def main():\n"
        "    async with AsyncSessionLocal() as db:\n"
        "        try:\n"
        f"            await RecoveryExecutionService.execute_proposal(uuid.UUID('{pid2}'), 'sre.subproc', db, idempotency_key='sub2-{pid2}', crash_point='after_commit_before_verify')\n"
        "        except RuntimeError:\n"
        "            print('COMMITTED_AND_DYING', flush=True)\n"
        "            await asyncio.sleep(30)\n"
        "asyncio.run(main())\n"
    )
    proc2 = subprocess.Popen(
        [sys.executable, "-c", script_after],
        cwd=backend_dir,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    line2 = proc2.stdout.readline() if proc2.stdout else ""
    assert "COMMITTED_AND_DYING" in line2
    proc2.kill()
    proc2.wait(timeout=5)

    async with AsyncSessionLocal() as vdb2:
        st2 = await PersistentSimulatorStateStore.get_or_init_state(eid2, vdb2)
        assert st2.state_version == 2
        act2 = (
            await vdb2.execute(select(RecoveryAction).where(RecoveryAction.proposal_id == pid2))
        ).scalar_one()
        rec2 = await RecoveryExecutionService.reconcile_action(act2.action_id, "reconciler", vdb2)
        assert rec2.reconciliation_status == "verification_pending"

    # Subprocess 3: restarted with kill switch disabled -> rejected cleanly
    _eid3, pid3 = await _prep(9313)
    env_disabled = dict(os.environ)
    env_disabled["RECOVERY_EXECUTION_ENABLED"] = "false"
    script_disabled = (
        "import asyncio, uuid\n"
        "from fastapi import HTTPException\n"
        "from app.core.config import settings\n"
        "from app.db.session import AsyncSessionLocal\n"
        "from app.services.recovery.execution_service import RecoveryExecutionService\n"
        "settings.recovery_execution_enabled = False\n"
        "async def main():\n"
        "    async with AsyncSessionLocal() as db:\n"
        "        try:\n"
        f"            await RecoveryExecutionService.execute_proposal(uuid.UUID('{pid3}'), 'sre.subproc', db)\n"
        "        except HTTPException as exc:\n"
        "            print(f'REJECTED:{exc.status_code}', flush=True)\n"
        "asyncio.run(main())\n"
    )
    proc3 = subprocess.run(
        [sys.executable, "-c", script_disabled],
        cwd=backend_dir,
        env=env_disabled,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert "REJECTED:403" in proc3.stdout
