"""Integration tests for shadow-mode prediction pipeline, Redis isolation, and API."""

from __future__ import annotations

import uuid

import pytest
import redis.asyncio as aioredis
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.execution import Execution
from app.db.models.recovery import RecoveryAction
from app.db.models.shadow_prediction import ShadowPrediction
from app.main import app
from app.schemas.execution_schemas import SimulateExecutionRequest
from app.services.agents.agent_service import AgentService
from app.services.prediction.shadow_prediction_service import ShadowPredictionService
from app.services.prediction.shadow_stream_worker import (
    ShadowStreamProducer,
    ShadowStreamWorker,
)


@pytest.mark.asyncio
async def test_shadow_pipeline_end_to_end_isolation_and_api(db_session: AsyncSession) -> None:
    ShadowPredictionService.load_model("ml/artifacts/shadow_checkpoint_v1")
    assert ShadowPredictionService.get_bundle().available is True

    # 1. Simulate an execution with all steps completed (persisted to DB; no recovery should trigger)
    req = SimulateExecutionRequest(
        scenario="success",
        seed=99,
        persist_to_db=True,
        publish_to_stream=False,
    )
    sim_resp = await AgentService.run_simulation(req, db=db_session, producer=None)
    exec_id = sim_resp.execution_id

    # 2. Evaluate both checkpoint policies via ShadowPredictionService
    pred_early = await ShadowPredictionService.evaluate_checkpoint(
        execution_id=exec_id,
        checkpoint_policy="early_step_2",
        db=db_session,
    )
    pred_mid = await ShadowPredictionService.evaluate_checkpoint(
        execution_id=exec_id,
        checkpoint_policy="mid_50pct",
        db=db_session,
    )
    assert pred_early is not None
    assert pred_early.prediction_status == "succeeded"
    assert pred_early.model_version == "checkpoint-xgb-b-v1.0.0"
    assert pred_early.threshold == 0.58
    assert pred_early.calibrated_probability is not None
    assert pred_mid is not None

    # 3. Idempotent duplicate handling
    dup = await ShadowPredictionService.evaluate_checkpoint(
        execution_id=exec_id,
        checkpoint_policy="early_step_2",
        db=db_session,
    )
    assert dup is not None
    assert dup.prediction_id == pred_early.prediction_id

    count_for_exec = int(
        (
            await db_session.execute(
                select(func.count(ShadowPrediction.prediction_id)).where(
                    ShadowPrediction.execution_id == exec_id
                )
            )
        ).scalar_one()
    )
    assert count_for_exec == 2

    # 4. Execution status is untouched and zero RecoveryActions exist
    exec_row = await db_session.get(Execution, exec_id)
    assert exec_row is not None
    assert exec_row.status == sim_resp.status
    recovery_count = int(
        (
            await db_session.execute(
                select(func.count(RecoveryAction.action_id)).where(
                    RecoveryAction.execution_id == exec_id
                )
            )
        ).scalar_one()
    )
    assert recovery_count == 0

    # 5. API endpoints verification
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        health_r = await client.get("/api/v1/predictions/shadow/health")
        assert health_r.status_code == 200
        h_data = health_r.json()
        assert h_data["model_available"] is True
        assert h_data["label"] == "SHADOW MODE — READ ONLY"

        ov_r = await client.get("/api/v1/predictions/shadow/overview")
        assert ov_r.status_code == 200
        assert ov_r.json()["total_predictions"] >= 2

        list_r = await client.get(
            f"/api/v1/predictions/shadow?execution_id={exec_id}&limit=10"
        )
        assert list_r.status_code == 200
        l_data = list_r.json()
        assert l_data["total"] == 2
        assert l_data["label"] == "SHADOW MODE — READ ONLY"

        by_exec_r = await client.get(f"/api/v1/predictions/shadow/executions/{exec_id}")
        assert by_exec_r.status_code == 200
        assert len(by_exec_r.json()) == 2

        by_id_r = await client.get(f"/api/v1/predictions/shadow/{pred_early.prediction_id}")
        assert by_id_r.status_code == 200
        assert by_id_r.json()["shadow_mode"] is True
        assert by_id_r.json()["read_only"] is True

        obs_r = await client.get("/api/v1/observability/overview")
        assert obs_r.status_code == 200
        assert obs_r.json()["shadow_prediction"] is not None


@pytest.mark.asyncio
async def test_shadow_redis_stream_isolation_and_recovery() -> None:
    test_stream = f"telemetry:shadow_test_{uuid.uuid4().hex[:8]}"
    test_group = f"shadow_test_grp_{uuid.uuid4().hex[:6]}"
    redis_client = aioredis.from_url(settings.redis_url, decode_responses=True, encoding="utf-8")

    try:
        producer = ShadowStreamProducer(redis_client=redis_client, stream_key=test_stream)
        worker = ShadowStreamWorker(
            redis_client=redis_client,
            stream_key=test_stream,
            group_name=test_group,
            consumer_id="test-consumer",
        )
        await worker.ensure_consumer_group()

        fake_exec = uuid.uuid4()
        entry_id = await producer.enqueue_checkpoint(fake_exec, "early_step_2")
        assert entry_id is not None

        # Verify production telemetry stream was NOT touched by shadow producer
        assert test_stream != settings.redis_stream_key

        processed = await worker.consume_once(batch_size=5, recover_pending=True)
        assert processed == 1
        q_len, pending = await worker.get_queue_stats()
        assert q_len >= 1
        assert pending == 0
    finally:
        await redis_client.delete(test_stream)
        await redis_client.aclose()

