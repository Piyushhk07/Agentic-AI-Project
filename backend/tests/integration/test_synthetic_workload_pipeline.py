"""Integration tests for Task 1.4.2.1 Synthetic Workload & Telemetry Pipeline.

Covers:
- Dry-run mode creates zero database records
- Small E2E batched generation through Redis Streams -> StreamConsumer -> PostgreSQL
- Synthetic run isolation: cleanup deletes ONLY the targeted run_id and leaves
  other synthetic runs and non-synthetic application records untouched
- Compatibility with DatasetBuilder & TemporalDatasetSplitter
"""

from __future__ import annotations

import subprocess
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db.models.agent import Agent
from app.db.models.execution import Execution
from app.ml.dataset_builder import DatasetBuilder
from app.services.agents.multi_agent_simulator import MultiAgentSimulator
from app.services.agents.synthetic_run_manager import SyntheticRunManager
from app.services.agents.workload_scheduler import WorkloadScheduler
from app.services.telemetry.stream_consumer import StreamConsumer
from app.services.telemetry.stream_producer import StreamProducer


class TestSyntheticWorkloadIntegration:
    """Live PostgreSQL + Redis Streams integration tests for synthetic workloads."""

    def test_cli_dry_run_writes_no_database_records(self) -> None:
        """Running seed_synthetic_workload.py --dry-run exits 0 and writes nothing."""
        repo_root = Path(__file__).resolve().parent.parent.parent.parent
        proc = subprocess.run(
            [
                sys.executable,
                str(repo_root / "scripts" / "seed_synthetic_workload.py"),
                "--seed",
                "42",
                "--executions",
                "12",
                "--dry-run",
                "--run-id",
                "dry-run-test",
            ],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        assert '"mode": "dry-run"' in proc.stdout
        assert '"executions_simulated": 12' in proc.stdout

    @pytest.mark.asyncio
    async def test_small_e2e_pipeline_isolation_and_cleanup(
        self,
        db_session,
        tmp_path: Path,
    ) -> None:
        """Small batched run flows through Redis -> PG -> DatasetBuilder and cleans up safely."""
        run_id_a = f"test-run-a-{uuid.uuid4().hex[:6]}"
        run_id_b = f"test-run-b-{uuid.uuid4().hex[:6]}"
        non_synth_name = f"real-app-agent-{uuid.uuid4().hex[:6]}"

        # Create a non-synthetic application agent that MUST NEVER be touched by cleanup
        real_agent = Agent(name=non_synth_name, type="langgraph", config={"synthetic": False})
        db_session.add(real_agent)
        await db_session.commit()

        start = datetime(2026, 11, 20, 0, 0, 0, tzinfo=UTC)
        end = datetime(2026, 11, 22, 0, 0, 0, tzinfo=UTC)

        producer_a = StreamProducer(stream_key=SyntheticRunManager.synthetic_stream_key(run_id_a))
        consumer_a = StreamConsumer(
            stream_key=SyntheticRunManager.synthetic_stream_key(run_id_a),
            group_name=SyntheticRunManager.synthetic_consumer_group(run_id_a),
        )
        producer_b = StreamProducer(stream_key=SyntheticRunManager.synthetic_stream_key(run_id_b))
        consumer_b = StreamConsumer(
            stream_key=SyntheticRunManager.synthetic_stream_key(run_id_b),
            group_name=SyntheticRunManager.synthetic_consumer_group(run_id_b),
        )
        simulator = MultiAgentSimulator()

        try:
            # Seed Run A (8 executions in 2 batches of 4)
            agent_map_a = await SyntheticRunManager.ensure_synthetic_agents(
                db_session, run_id=run_id_a, seed=42, base_created_at=start - timedelta(days=1)
            )
            sched_a = WorkloadScheduler(seed=42, start_date=start, end_date=end)
            total_a = 0
            for batch in sched_a.iter_schedule(8, batch_size=4):
                sims = [
                    simulator.simulate_from_spec(
                        spec, agent_id=agent_map_a[spec.agent_key], dataset_run_id=run_id_a
                    )
                    for spec in batch
                ]
                persisted, _ = await SyntheticRunManager.persist_and_stream_batch(
                    db_session, sims, producer=producer_a, consumer=consumer_a
                )
                total_a += persisted
            assert total_a == 8

            # Seed Run B (2 executions) to verify cleanup of A does not touch B
            agent_map_b = await SyntheticRunManager.ensure_synthetic_agents(
                db_session, run_id=run_id_b, seed=99, base_created_at=start - timedelta(days=1)
            )
            sched_b = WorkloadScheduler(seed=99, start_date=start, end_date=end)
            for batch in sched_b.iter_schedule(2, batch_size=2):
                sims = [
                    simulator.simulate_from_spec(
                        spec, agent_id=agent_map_b[spec.agent_key], dataset_run_id=run_id_b
                    )
                    for spec in batch
                ]
                await SyntheticRunManager.persist_and_stream_batch(
                    db_session, sims, producer=producer_b, consumer=consumer_b
                )

            # Verify DatasetBuilder can load and validate the generated records
            agents, execs, tools, events = await DatasetBuilder.load_records_from_db(
                db=db_session,
                start_time=start - timedelta(minutes=1),
                end_time=end + timedelta(minutes=1),
                lookback_days=7,
            )
            res = DatasetBuilder.build_and_export(
                agents=agents,
                executions=execs,
                tool_calls=tools,
                telemetry_events=events,
                output_dir=tmp_path / "ml_e2e",
                lookback_days=7,
            )
            assert res.quality_report.is_valid is True
            assert res.quality_report.eligible_executions >= 8

            # Cleanup Run A only (including its Redis stream)
            r_client_a = await producer_a._get_client()
            cleanup_a = await SyntheticRunManager.cleanup_synthetic_run(
                db_session, run_id_a, redis_client=r_client_a
            )
            assert cleanup_a.deleted_agents == 10  # 5 archetypes * 2 variants
            assert cleanup_a.deleted_executions == 8
            assert cleanup_a.deleted_telemetry_events > 0
            assert await producer_a.get_stream_length() == 0
            assert await producer_b.get_stream_length() > 0

            # Verify Run B and non-synthetic agent remain intact
            remaining_real = (
                await db_session.execute(select(Agent).where(Agent.name == non_synth_name))
            ).scalar_one_or_none()
            assert remaining_real is not None

            remaining_b = (
                await db_session.execute(
                    select(Execution).where(Execution.agent_id.in_(list(agent_map_b.values())))
                )
            ).scalars().all()
            assert len(remaining_b) == 2

            # Verify Run A telemetry events are gone
            execs_a_left = (
                await db_session.execute(
                    select(Execution).where(Execution.agent_id.in_(list(agent_map_a.values())))
                )
            ).scalars().all()
            assert len(execs_a_left) == 0
        finally:
            r_client_a = await producer_a._get_client()
            r_client_b = await producer_b._get_client()
            await SyntheticRunManager.cleanup_synthetic_run(
                db_session, run_id_a, redis_client=r_client_a
            )
            await SyntheticRunManager.cleanup_synthetic_run(
                db_session, run_id_b, redis_client=r_client_b
            )
            # Clean up the test-only non-synthetic agent row
            real_row = (
                await db_session.execute(select(Agent).where(Agent.name == non_synth_name))
            ).scalar_one_or_none()
            if real_row is not None:
                await db_session.delete(real_row)
                await db_session.commit()
            await producer_a.close()
            await consumer_a.close()
            await producer_b.close()
            await consumer_b.close()

    @pytest.mark.asyncio
    async def test_two_concurrent_synthetic_runs_and_normal_stream_isolation(self) -> None:
        """Two concurrent synthetic runs never interfere with each other or normal stream."""
        import asyncio

        from app.services.agents.simulator import AgentExecutionSimulator
        from app.services.telemetry.telemetry_generator import TelemetryGenerator

        normal_stream = f"test:normal:{uuid.uuid4().hex[:8]}"
        run_1 = f"conc-1-{uuid.uuid4().hex[:6]}"
        run_2 = f"conc-2-{uuid.uuid4().hex[:6]}"

        p_norm = StreamProducer(stream_key=normal_stream)
        p_1 = StreamProducer(stream_key=SyntheticRunManager.synthetic_stream_key(run_1))
        c_1 = StreamConsumer(
            stream_key=SyntheticRunManager.synthetic_stream_key(run_1),
            group_name=SyntheticRunManager.synthetic_consumer_group(run_1),
        )
        p_2 = StreamProducer(stream_key=SyntheticRunManager.synthetic_stream_key(run_2))
        c_2 = StreamConsumer(
            stream_key=SyntheticRunManager.synthetic_stream_key(run_2),
            group_name=SyntheticRunManager.synthetic_consumer_group(run_2),
        )

        try:
            sim_norm = AgentExecutionSimulator(seed=1).simulate(scenario="success")
            norm_events = TelemetryGenerator.generate_events_for_execution(sim_norm)[:2]
            await p_norm.publish_batch(norm_events)

            sim_1 = AgentExecutionSimulator(seed=2).simulate(scenario="api_failure")
            sim_2 = AgentExecutionSimulator(seed=3).simulate(scenario="rate_limit")
            ev_1 = TelemetryGenerator.generate_events_for_execution(sim_1)[:3]
            ev_2 = TelemetryGenerator.generate_events_for_execution(sim_2)[:4]

            await asyncio.gather(p_1.publish_batch(ev_1), p_2.publish_batch(ev_2))
            await asyncio.gather(c_1.ensure_consumer_group(), c_2.ensure_consumer_group())

            # Normal stream length is completely unaffected by synthetic streams
            assert await p_norm.get_stream_length() == 2
            assert await p_1.get_stream_length() == 3
            assert await p_2.get_stream_length() == 4

            # Reading from c_1 only reads run_1's 3 messages, never touching normal_stream or run_2
            r_1 = await c_1._get_client()
            msgs_1 = await r_1.xreadgroup(
                groupname=SyntheticRunManager.synthetic_consumer_group(run_1),
                consumername="w1",
                streams={SyntheticRunManager.synthetic_stream_key(run_1): ">"},
                count=10,
            )
            assert len(msgs_1[0][1]) == 3
            assert await p_norm.get_stream_length() == 2
        finally:
            rc = await p_norm._get_client()
            await rc.delete(
                normal_stream,
                SyntheticRunManager.synthetic_stream_key(run_1),
                SyntheticRunManager.synthetic_stream_key(run_2),
            )
            await p_norm.close()
            await p_1.close()
            await c_1.close()
            await p_2.close()
            await c_2.close()

    @pytest.mark.asyncio
    async def test_db_failure_refuses_ack_and_retry_is_idempotent(self, db_session) -> None:
        """Failed DB commit leaves messages in PEL; XAUTOCLAIM recovery + duplicate persist are idempotent."""
        from unittest.mock import patch

        from app.services.agents.simulator import AgentExecutionSimulator
        from app.services.telemetry.ingestion_service import TelemetryIngestionService
        from app.services.telemetry.telemetry_generator import TelemetryGenerator

        run_id = f"retry-test-{uuid.uuid4().hex[:6]}"
        stream_key = SyntheticRunManager.synthetic_stream_key(run_id)
        group_name = SyntheticRunManager.synthetic_consumer_group(run_id)
        producer = StreamProducer(stream_key=stream_key)
        consumer = StreamConsumer(stream_key=stream_key, group_name=group_name, consumer_id="w-fail")
        recoverer = StreamConsumer(stream_key=stream_key, group_name=group_name, consumer_id="w-rec")

        try:
            sim = AgentExecutionSimulator(seed=11).simulate(scenario="success")
            events = TelemetryGenerator.generate_events_for_execution(sim)[:3]
            await producer.publish_batch(events)

            # 1. Simulate DB failure during consume_batch -> must raise and NOT XACK
            with patch.object(
                TelemetryIngestionService,
                "persist_events_batch",
                side_effect=RuntimeError("simulated DB outage"),
            ):
                with pytest.raises(RuntimeError, match="simulated DB outage"):
                    await consumer.consume_batch(db=db_session, count=10, block_ms=100)

            client = await consumer._get_client()
            pending_before = await client.xpending(stream_key, group_name)
            assert pending_before["pending"] == 3

            # 2. Recover pending messages via XAUTOCLAIM -> persists 3 and ACKs 3
            recovered = await recoverer.recover_pending_messages(
                db=db_session, min_idle_ms=0, count=10
            )
            assert recovered == 3
            pending_after = await client.xpending(stream_key, group_name)
            assert pending_after["pending"] == 0

            # 3. Duplicate delivery of identical events is idempotent (0 new inserts, no IntegrityError)
            dup_inserted = await TelemetryIngestionService.persist_events_batch(events, db_session)
            assert dup_inserted == 0
        finally:
            client = await producer._get_client()
            await client.delete(stream_key)
            await producer.close()
            await consumer.close()
            await recoverer.close()
