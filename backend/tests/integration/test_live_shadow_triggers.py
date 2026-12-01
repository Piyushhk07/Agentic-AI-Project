"""Integration tests for genuine live in-flight shadow checkpoint triggers & Redis reliability."""

from __future__ import annotations

import asyncio
import time
import uuid
from unittest.mock import patch

import pytest
import redis.asyncio as aioredis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.execution import ExecutionStep
from app.db.models.recovery import RecoveryAction
from app.db.models.shadow_prediction import ShadowPrediction
from app.services.agents.agent_service import AgentService
from app.services.agents.simulator import AgentExecutionSimulator
from app.services.prediction.shadow_prediction_service import ShadowPredictionService
from app.services.prediction.shadow_stream_worker import (
    ShadowStreamProducer,
    ShadowStreamWorker,
)
from app.services.telemetry.telemetry_generator import TelemetryGenerator


@pytest.mark.asyncio
async def test_live_checkpoint_triggers_before_next_step_and_non_blocking_under_slow_inference(
    db_session: AsyncSession,
) -> None:
    """Prove early_step_2 and mid_50pct enqueue while status=='running' before subsequent steps,
    and that a 0.5s delayed model inference does not block execution completion."""
    ShadowPredictionService.load_model("ml/artifacts/shadow_checkpoint_v1")
    test_stream = f"telemetry:shadow_live_{uuid.uuid4().hex[:8]}"
    test_group = f"shadow_live_grp_{uuid.uuid4().hex[:6]}"
    redis_client = aioredis.from_url(settings.redis_url, decode_responses=True, encoding="utf-8")

    try:
        producer = ShadowStreamProducer(redis_client=redis_client, stream_key=test_stream)
        worker = ShadowStreamWorker(
            redis_client=redis_client,
            stream_key=test_stream,
            group_name=test_group,
        )
        await worker.ensure_consumer_group()

        sim = AgentExecutionSimulator(seed=101).simulate(scenario="success")
        assert len(sim.steps) >= 4
        events = TelemetryGenerator.generate_events_for_execution(sim)

        observed_triggers: list[tuple[str, str, int]] = []
        original_enqueue = producer.enqueue_checkpoint

        async def _spy_enqueue(exec_id: uuid.UUID, policy: str) -> str | None:
            # Verify step count currently committed in DB when trigger fires
            step_count_now = int(
                (
                    await db_session.execute(
                        select(func.count(ExecutionStep.step_id)).where(
                            ExecutionStep.execution_id == exec_id
                        )
                    )
                ).scalar_one()
            )
            exec_row = await db_session.get(
                type(await db_session.get(ExecutionStep, sim.steps[0].step_id))
                if False
                else __import__("app.db.models.execution", fromlist=["Execution"]).Execution,
                exec_id,
            )
            observed_triggers.append((policy, exec_row.status if exec_row else "none", step_count_now))
            return await original_enqueue(exec_id, policy)

        # Deliberately delay model inference by 1.5s (less than 2.0s timeout)
        orig_predict = ShadowPredictionService._predict_sync
        inf_finished_at: list[float] = []

        def _slow_predict(row: dict) -> tuple[float, float]:
            time.sleep(1.5)
            res = orig_predict(row)
            inf_finished_at.append(time.perf_counter())
            return res

        worker_task = asyncio.create_task(worker.run_loop())
        try:
            with (
                patch.object(producer, "enqueue_checkpoint", side_effect=_spy_enqueue),
                patch.object(ShadowPredictionService, "_predict_sync", side_effect=_slow_predict),
            ):
                t0 = time.perf_counter()
                exec_row = await AgentService.run_simulated_execution_incrementally(
                    sim_data=sim,
                    events=events,
                    db=db_session,
                    persist_telemetry_directly=True,
                    shadow_producer=producer,
                )
                exec_finished_at = time.perf_counter()
                exec_elapsed = exec_finished_at - t0

                # Execution must finish well before two sequential 1.5s inferences (3.0s)
                assert exec_elapsed < 2.5
                assert exec_row.status == "succeeded"

                # Wait for async worker to finish both slow inferences
                for _ in range(50):
                    cnt = int(
                        (
                            await db_session.execute(
                                select(func.count(ShadowPrediction.prediction_id)).where(
                                    ShadowPrediction.execution_id == sim.execution_id
                                )
                            )
                        ).scalar_one()
                    )
                    if cnt == 2:
                        break
                    await asyncio.sleep(0.1)
        finally:
            worker_task.cancel()
            try:
                await worker_task
            except asyncio.CancelledError:
                pass

        # Verify trigger order & exact DB state at trigger time
        assert observed_triggers == [
            ("early_step_2", "running", 2),
            ("mid_50pct", "running", 3),
        ]

        preds = (
            await db_session.execute(
                select(ShadowPrediction)
                .where(ShadowPrediction.execution_id == sim.execution_id)
                .order_by(ShadowPrediction.checkpoint_step.asc())
            )
        ).scalars().all()
        assert len(preds) == 2
        assert [p.checkpoint_policy for p in preds] == ["early_step_2", "mid_50pct"]

        # Verify zero recovery actions were created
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
    finally:
        await redis_client.delete(test_stream)
        await redis_client.aclose()


@pytest.mark.asyncio
async def test_terminal_execution_never_receives_new_checkpoint_triggers() -> None:
    exec_id = uuid.uuid4()
    for status in ("succeeded", "failed", "timeout", "cancelled", "pending"):
        res = await AgentService.enqueue_shadow_checkpoint_for_step(
            execution_id=exec_id,
            execution_status=status,
            checkpoint_policy="early_step_2",
        )
        assert res is None


@pytest.mark.asyncio
async def test_redis_burst_over_500_events_and_restart_pending_recovery() -> None:
    """Prove >500-event bursts are not silently trimmed and pending messages survive restart."""
    test_stream = f"telemetry:shadow_burst_{uuid.uuid4().hex[:8]}"
    test_group = f"shadow_burst_grp_{uuid.uuid4().hex[:6]}"
    redis_client = aioredis.from_url(settings.redis_url, decode_responses=True, encoding="utf-8")

    try:
        producer = ShadowStreamProducer(redis_client=redis_client, stream_key=test_stream)
        worker1 = ShadowStreamWorker(
            redis_client=redis_client,
            stream_key=test_stream,
            group_name=test_group,
        )
        await worker1.ensure_consumer_group()

        # Enqueue 550 events while worker is down
        for _ in range(550):
            await producer.enqueue_checkpoint(uuid.uuid4(), "early_step_2")

        q_len, _ = await worker1.get_queue_stats()
        assert q_len == 550

        # Simulate DB outage on first read -> messages stay in PEL (not XACKed)
        with patch(
            "app.services.prediction.shadow_stream_worker.ShadowPredictionService.evaluate_checkpoint",
            side_effect=RuntimeError("DB outage"),
        ):
            ok_count = await worker1.consume_once(batch_size=10, recover_pending=False)
            assert ok_count == 0

        _, pending_after_outage = await worker1.get_queue_stats()
        assert pending_after_outage == 10

        # Simulate worker restart (new ShadowStreamWorker instance with default consumer_id)
        worker2 = ShadowStreamWorker(
            redis_client=redis_client,
            stream_key=test_stream,
            group_name=test_group,
        )
        # DB recovers -> all 10 pending messages are recovered and XACKed
        recovered = await worker2.consume_once(batch_size=10, recover_pending=True)
        assert recovered == 10
        _, pending_after_recovery = await worker2.get_queue_stats()
        assert pending_after_recovery == 0

        # Remaining 540 unconsumed events are still intact in the stream
        q_len_after, _ = await worker2.get_queue_stats()
        assert q_len_after == 550

        # Safe trim_acknowledged with max_retention=5000 does not touch unconsumed messages
        trimmed = await worker2.trim_acknowledged(max_retention=5000)
        assert trimmed == 0
    finally:
        await redis_client.delete(test_stream)
        await redis_client.aclose()

