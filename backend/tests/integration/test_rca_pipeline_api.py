"""Integration tests for confirmed & predictive RCA, cutoff enforcement, Redis worker, and API."""

from __future__ import annotations

import uuid
from unittest.mock import patch

import pytest
import redis.asyncio as aioredis
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.execution import Execution
from app.db.models.recovery import RecoveryAction
from app.main import app
from app.schemas.execution_schemas import SimulateExecutionRequest
from app.services.agents.agent_service import AgentService
from app.services.prediction.shadow_prediction_service import ShadowPredictionService
from app.services.rca.rca_service import RcaService
from app.services.rca.rca_stream_worker import RcaStreamProducer, RcaStreamWorker


@pytest.mark.asyncio
async def test_confirmed_and_predictive_rca_cutoff_isolation_and_api(
    db_session: AsyncSession,
) -> None:
    ShadowPredictionService.load_model("ml/artifacts/shadow_checkpoint_v1")

    # 1. Confirmed failure RCA
    sim_fail = await AgentService.run_simulation(
        SimulateExecutionRequest(
            scenario="tool_timeout",
            seed=202,
            persist_to_db=True,
            publish_to_stream=False,
        ),
        db=db_session,
        producer=None,
    )
    exec_fail_id = sim_fail.execution_id

    from tests.conftest import create_authenticated_headers

    op_headers = await create_authenticated_headers("rca.op@agentic.local", "OPERATOR")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        post_conf = await client.post(
            f"/api/v1/rca/executions/{exec_fail_id}",
            headers=op_headers,
        )
        assert post_conf.status_code == 202
        conf_data = post_conf.json()
        assert conf_data["analysis_type"] == "confirmed"
        assert conf_data["rca_status"] == "completed"
        report_id = conf_data["report_id"]

        # Duplicate request is idempotent (returns same report_id)
        post_conf_dup = await client.post(
            f"/api/v1/rca/executions/{exec_fail_id}",
            headers=op_headers,
        )
        assert post_conf_dup.status_code == 202
        assert post_conf_dup.json()["report_id"] == report_id

        # 2. Predictive RCA with strict checkpoint cutoff enforcement
        sim_succ = await AgentService.run_simulation(
            SimulateExecutionRequest(
                scenario="success",
                seed=203,
                persist_to_db=True,
                publish_to_stream=False,
            ),
            db=db_session,
            producer=None,
        )
        pred_early = await ShadowPredictionService.evaluate_checkpoint(
            execution_id=sim_succ.execution_id,
            checkpoint_policy="early_step_2",
            db=db_session,
        )
        assert pred_early is not None

        # Run predictive RCA directly with cutoff = pred_early.checkpoint_timestamp
        pred_report = await RcaService.analyze_execution(
            execution_id=sim_succ.execution_id,
            db=db_session,
            analysis_type="predictive",
            prediction_id=pred_early.prediction_id,
            cutoff_time=pred_early.checkpoint_timestamp,
        )
        assert pred_report is not None
        assert pred_report.analysis_type == "predictive"
        assert pred_report.rca_status == "provisional"
        assert pred_report.evidence_cutoff_at == pred_early.checkpoint_timestamp

        # Verify NO future steps (> step 2) leaked into predictive evidence
        step_obs = [
            e["field_or_observation"]
            for e in pred_report.evidence
            if e["evidence_type"] == "execution_step"
        ]
        assert "step_3" not in step_obs
        assert "step_4" not in step_obs

        # Verify API GET endpoints
        list_r = await client.get(f"/api/v1/rca?execution_id={exec_fail_id}")
        assert list_r.status_code == 200
        assert list_r.json()["total"] == 1

        detail_r = await client.get(f"/api/v1/rca/{report_id}")
        assert detail_r.status_code == 200
        assert detail_r.json()["read_only"] is True

        by_exec_r = await client.get(f"/api/v1/rca/executions/{sim_succ.execution_id}")
        assert by_exec_r.status_code == 200
        assert len(by_exec_r.json()) == 1

        health_r = await client.get("/api/v1/rca/health")
        assert health_r.status_code == 200
        assert health_r.json()["rca_enabled"] is True

        obs_r = await client.get("/api/v1/observability/overview")
        assert obs_r.status_code == 200
        assert obs_r.json()["rca"] is not None

    # Confirm zero recovery actions & unchanged execution statuses
    rec_cnt = int(
        (
            await db_session.execute(
                select(func.count(RecoveryAction.action_id)).where(
                    RecoveryAction.execution_id.in_([exec_fail_id, sim_succ.execution_id])
                )
            )
        ).scalar_one()
    )
    assert rec_cnt == 0
    ex_row = await db_session.get(Execution, exec_fail_id)
    assert ex_row is not None
    assert ex_row.status == sim_fail.status


@pytest.mark.asyncio
async def test_rca_redis_worker_isolation_and_pending_recovery() -> None:
    test_stream = f"telemetry:rca_test_{uuid.uuid4().hex[:8]}"
    test_group = f"rca_test_grp_{uuid.uuid4().hex[:6]}"
    redis_client = aioredis.from_url(settings.redis_url, decode_responses=True, encoding="utf-8")

    try:
        producer = RcaStreamProducer(redis_client=redis_client, stream_key=test_stream)
        worker1 = RcaStreamWorker(
            redis_client=redis_client,
            stream_key=test_stream,
            group_name=test_group,
        )
        await worker1.ensure_consumer_group()

        await producer.enqueue_rca(uuid.uuid4(), analysis_type="confirmed")

        # Simulate DB outage -> stays pending in PEL
        with patch(
            "app.services.rca.rca_stream_worker.RcaService.analyze_execution",
            side_effect=RuntimeError("DB outage"),
        ):
            assert await worker1.consume_once(batch_size=5, recover_pending=False) == 0

        _, pending = await worker1.get_queue_stats()
        assert pending == 1

        # Restarted worker recovers pending message
        worker2 = RcaStreamWorker(
            redis_client=redis_client,
            stream_key=test_stream,
            group_name=test_group,
        )
        assert await worker2.consume_once(batch_size=5, recover_pending=True) == 1
        _, pending_after = await worker2.get_queue_stats()
        assert pending_after == 0
    finally:
        await redis_client.delete(test_stream)
        await redis_client.aclose()


@pytest.mark.asyncio
async def test_provisional_early_to_mid_to_confirmed_lifecycle_preserves_history(
    db_session: AsyncSession,
) -> None:
    """Prove early_step_2 -> mid_50pct -> confirmed preserves all 3 reports with supersession links."""
    ShadowPredictionService.load_model("ml/artifacts/shadow_checkpoint_v1")
    sim = await AgentService.run_simulation(
        SimulateExecutionRequest(
            scenario="success",
            seed=303,
            persist_to_db=True,
            publish_to_stream=False,
        ),
        db=db_session,
        producer=None,
    )
    exec_id = sim.execution_id

    pred_early = await ShadowPredictionService.evaluate_checkpoint(exec_id, "early_step_2", db_session)
    pred_mid = await ShadowPredictionService.evaluate_checkpoint(exec_id, "mid_50pct", db_session)
    assert pred_early is not None and pred_mid is not None

    r_early = await RcaService.analyze_execution(
        execution_id=exec_id,
        db=db_session,
        analysis_type="predictive",
        prediction_id=pred_early.prediction_id,
        checkpoint_policy="early_step_2",
        cutoff_time=pred_early.checkpoint_timestamp,
    )
    assert r_early is not None
    assert r_early.rca_status == "provisional"
    assert r_early.checkpoint_policy == "early_step_2"

    # Midpoint predictive RCA supersedes early_step_2 without overwriting it
    r_mid = await RcaService.analyze_execution(
        execution_id=exec_id,
        db=db_session,
        analysis_type="predictive",
        prediction_id=pred_mid.prediction_id,
        checkpoint_policy="mid_50pct",
        cutoff_time=pred_mid.checkpoint_timestamp,
    )
    assert r_mid is not None
    assert r_mid.report_id != r_early.report_id
    assert r_mid.rca_status == "provisional"
    await db_session.refresh(r_early)
    assert r_early.rca_status == "superseded"
    assert r_early.superseded_by_report_id == r_mid.report_id
    assert r_early.evidence_cutoff_at == pred_early.checkpoint_timestamp

    # Confirmed RCA after execution succeeds supersedes mid_50pct without overwriting it
    r_conf = await RcaService.analyze_execution(
        execution_id=exec_id,
        db=db_session,
        analysis_type="confirmed",
    )
    assert r_conf is not None
    assert r_conf.rca_status in ("completed", "inconclusive")
    await db_session.refresh(r_mid)
    assert r_mid.rca_status == "superseded"
    assert r_mid.superseded_by_report_id == r_conf.report_id

    all_reports = await RcaService.get_reports_for_execution(exec_id, db_session)
    assert len(all_reports) == 3
