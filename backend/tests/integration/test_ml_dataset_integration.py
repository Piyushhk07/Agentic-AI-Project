"""Integration test for ML DatasetBuilder against live PostgreSQL."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.db.models.agent import Agent
from app.db.models.execution import Execution, ToolCall
from app.db.models.telemetry import TelemetryEvent
from app.ml.dataset_builder import DatasetBuilder


class TestMlDatasetPostgresIntegration:
    """Tests loading real PostgreSQL records and building/exporting a validated dataset."""

    @pytest.mark.asyncio
    async def test_load_and_export_from_postgres(
        self,
        db_session,
        tmp_path: Path,
    ) -> None:
        """DatasetBuilder loads from PostgreSQL, builds features, validates, and exports CSVs."""
        suffix = uuid.uuid4().hex[:8]
        t0 = datetime.now(UTC) - timedelta(hours=1)

        agent = Agent(
            name=f"ml-test-agent-{suffix}",
            type="langgraph",
            config={"expected_steps": 4},
        )
        db_session.add(agent)
        await db_session.flush()

        e1 = Execution(
            agent_id=agent.agent_id,
            task_id=f"ml-t1-{suffix}",
            status="succeeded",
            started_at=t0,
            completed_at=t0 + timedelta(seconds=10),
        )
        e2 = Execution(
            agent_id=agent.agent_id,
            task_id=f"ml-t2-{suffix}",
            status="failed",
            started_at=t0 + timedelta(minutes=5),
            completed_at=t0 + timedelta(minutes=5, seconds=20),
            error_message="tool timeout",
        )
        e3 = Execution(
            agent_id=agent.agent_id,
            task_id=f"ml-t3-{suffix}",
            status="cancelled",
            started_at=t0 + timedelta(minutes=10),
            completed_at=t0 + timedelta(minutes=10, seconds=2),
        )
        db_session.add_all([e1, e2, e3])
        await db_session.flush()

        db_session.add(
            ToolCall(
                execution_id=e1.execution_id,
                tool_name="search_web",
                latency_ms=120,
                success=True,
                called_at=t0 + timedelta(seconds=2),
            )
        )
        db_session.add(
            TelemetryEvent(
                execution_id=e1.execution_id,
                event_type="token_count",
                severity="info",
                payload={"total_tokens": 350},
                created_at=t0 + timedelta(seconds=3),
            )
        )
        await db_session.flush()

        try:
            agents, executions, tool_calls, telemetry = await DatasetBuilder.load_records_from_db(
                db=db_session,
                start_time=t0 - timedelta(minutes=1),
                end_time=t0 + timedelta(minutes=15),
                lookback_days=7,
            )

            out_dir = tmp_path / "ml_out"
            result = DatasetBuilder.build_and_export(
                agents=agents,
                executions=executions,
                tool_calls=tool_calls,
                telemetry_events=telemetry,
                output_dir=out_dir,
                lookback_days=7,
                seed=42,
            )

            assert result.quality_report.is_valid is True
            assert result.quality_report.eligible_executions >= 2
            assert result.manifest["provenance"]["filtering_mode"] == "unfiltered"
            assert (out_dir / "dataset.csv").exists()
            assert (out_dir / "manifest.json").exists()
            assert (out_dir / "quality_report.json").exists()
        finally:
            await db_session.rollback()

    @pytest.mark.asyncio
    async def test_explicit_dataset_run_id_excludes_foreign_records(
        self,
        db_session,
        tmp_path: Path,
    ) -> None:
        """Explicit dataset_run_id isolates target run and excludes foreign/non-synthetic rows."""
        suffix = uuid.uuid4().hex[:8]
        target_run = f"ml-iso-{suffix}"
        foreign_run = f"ml-foreign-{suffix}"
        t0 = datetime.now(UTC) - timedelta(hours=2)

        target_agent = Agent(
            name=f"sim-{target_run}-langgraph-0",
            type="langgraph",
            config={"synthetic": True, "dataset_run_id": target_run, "expected_steps": 5},
        )
        foreign_agent = Agent(
            name=f"sim-{foreign_run}-react-0",
            type="react",
            config={"synthetic": True, "dataset_run_id": foreign_run, "expected_steps": 5},
        )
        normal_agent = Agent(
            name=f"normal-app-{suffix}",
            type="custom",
            config={"synthetic": False},
        )
        db_session.add_all([target_agent, foreign_agent, normal_agent])
        await db_session.flush()

        e_tgt_1 = Execution(
            agent_id=target_agent.agent_id,
            task_id=f"task-1-{suffix}",
            status="succeeded",
            started_at=t0,
            completed_at=t0 + timedelta(seconds=10),
        )
        e_tgt_2 = Execution(
            agent_id=target_agent.agent_id,
            task_id=f"task-2-{suffix}",
            status="failed",
            started_at=t0 + timedelta(minutes=10),
            completed_at=t0 + timedelta(minutes=11),
        )
        e_tgt_3 = Execution(
            agent_id=target_agent.agent_id,
            task_id=f"task-3-{suffix}",
            status="succeeded",
            started_at=t0 + timedelta(minutes=20),
            completed_at=t0 + timedelta(minutes=21),
        )
        e_foreign = Execution(
            agent_id=foreign_agent.agent_id,
            task_id=f"task-f-{suffix}",
            status="failed",
            started_at=t0 + timedelta(minutes=5),
            completed_at=t0 + timedelta(minutes=6),
        )
        e_normal = Execution(
            agent_id=normal_agent.agent_id,
            task_id=f"task-n-{suffix}",
            status="failed",
            started_at=t0 + timedelta(minutes=15),
            completed_at=t0 + timedelta(minutes=16),
        )
        db_session.add_all([e_tgt_1, e_tgt_2, e_tgt_3, e_foreign, e_normal])
        await db_session.flush()

        try:
            # Empty/whitespace run_id must be rejected
            with pytest.raises(ValueError, match="non-empty"):
                await DatasetBuilder.load_records_from_db(db=db_session, dataset_run_id="   ")

            agents, executions, tools, events = await DatasetBuilder.load_records_from_db(
                db=db_session,
                start_time=t0 - timedelta(minutes=1),
                end_time=t0 + timedelta(minutes=30),
                lookback_days=7,
                dataset_run_id=target_run,
            )
            assert len(agents) == 1
            assert len(executions) == 3

            res = DatasetBuilder.build_and_export(
                agents=agents,
                executions=executions,
                tool_calls=tools,
                telemetry_events=events,
                output_dir=tmp_path / "isolated_v3",
                lookback_days=7,
                dataset_run_id=target_run,
            )
            prov = res.manifest["provenance"]
            assert prov["dataset_run_id"] == target_run
            assert prov["filtering_mode"] == "explicit_synthetic_run"
            assert prov["eligible_supervised_executions"] == 3
            assert res.split_result.train is not None
        finally:
            await db_session.rollback()

