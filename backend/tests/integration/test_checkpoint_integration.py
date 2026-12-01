"""PostgreSQL integration test for Task 1.4.4.1 Checkpoint Dataset Pipeline."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.db.models.agent import Agent
from app.db.models.execution import Execution, ExecutionStep, ToolCall
from app.db.models.telemetry import TelemetryEvent
from app.ml.checkpoints.checkpoint_dataset_builder import CheckpointDatasetBuilder


class TestCheckpointPostgresIntegration:
    """Verifies CheckpointDatasetBuilder end-to-end against live PostgreSQL."""

    @pytest.mark.asyncio
    async def test_load_and_build_checkpoints_from_postgres(
        self,
        db_session,
        tmp_path: Path,
    ) -> None:
        suffix = uuid.uuid4().hex[:8]
        run_id = f"cp-int-{suffix}"
        t0 = datetime.now(UTC) - timedelta(hours=1)

        agent = Agent(
            name=f"sim-{run_id}-langgraph-0",
            type="langgraph",
            config={"synthetic": True, "dataset_run_id": run_id, "expected_steps": 6},
        )
        db_session.add(agent)
        await db_session.flush()

        ex = Execution(
            agent_id=agent.agent_id,
            task_id=f"task-{suffix}",
            status="failed",
            started_at=t0,
            completed_at=t0 + timedelta(seconds=12),
            outcome={"scenario": "api_failure"},
        )
        db_session.add(ex)
        await db_session.flush()

        for step_num in range(1, 6):
            st = ExecutionStep(
                execution_id=ex.execution_id,
                step_number=step_num,
                step_type="plan" if step_num == 1 else "tool_call",
                latency_ms=2000,
                started_at=t0 + timedelta(seconds=(step_num - 1) * 2),
            )
            db_session.add(st)
            await db_session.flush()
            if step_num == 2:
                db_session.add(
                    ToolCall(
                        execution_id=ex.execution_id,
                        step_id=st.step_id,
                        tool_name="http_api",
                        latency_ms=800,
                        success=False,
                        error_message="HTTP 503",
                        called_at=t0 + timedelta(seconds=2),
                    )
                )

        db_session.add(
            TelemetryEvent(
                execution_id=ex.execution_id,
                event_type="token_count",
                severity="info",
                payload={"total_tokens": 250},
                created_at=t0 + timedelta(seconds=1),
            )
        )
        await db_session.flush()

        try:
            agents, execs, steps, tools, events = await CheckpointDatasetBuilder.load_records_from_db(
                db=db_session,
                start_time=t0 - timedelta(minutes=1),
                end_time=t0 + timedelta(minutes=5),
                lookback_days=7,
                dataset_run_id=run_id,
            )
            assert len(execs) == 1
            assert len(steps) == 5

            res = CheckpointDatasetBuilder.build_and_export(
                agents=agents,
                executions=execs,
                steps=steps,
                tool_calls=tools,
                telemetry_events=events,
                output_dir=tmp_path / "cp_out",
                dataset_run_id=run_id,
            )
            assert res.quality_report.is_valid is True
            assert res.quality_report.total_checkpoints == 2
            assert res.quality_report.ingestion_time_available is False
        finally:
            await db_session.rollback()

