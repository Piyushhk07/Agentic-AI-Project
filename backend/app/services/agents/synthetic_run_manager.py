"""Synthetic Run Isolation, Persistence, and Cleanup Manager.

Manages explicit synthetic-run isolation using existing PostgreSQL schemas
(no database migration required):
- Every synthetic agent is registered with:
    name = f"sim-{run_id}-{agent_key}"
    config = {"synthetic": True, "dataset_run_id": run_id, ...}
- Every synthetic execution is linked via FK `agent_id` to that run's agents.
- Transactional cleanup requires an explicit non-empty `run_id` and restricts
  deletion strictly to records belonging to that `dataset_run_id`.
- Real application agents, executions, and telemetry are never touched.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.agent import Agent
from app.db.models.execution import Execution, ExecutionStep, ToolCall
from app.db.models.telemetry import TelemetryEvent
from app.services.agents.multi_agent_simulator import MultiAgentSimulatedExecution
from app.services.agents.workload_profiles import ARCHETYPE_PROFILES
from app.services.telemetry.stream_consumer import StreamConsumer
from app.services.telemetry.stream_producer import StreamProducer
from app.services.telemetry.telemetry_generator import TelemetryGenerator


@dataclass(frozen=True)
class CleanupResult:
    """Summary of records deleted for a single synthetic dataset_run_id."""

    run_id: str
    deleted_telemetry_events: int
    deleted_executions: int
    deleted_agents: int


class SyntheticRunManager:
    """Handles isolated synthetic agent registration, batched ingestion, and cleanup."""

    @staticmethod
    def synthetic_stream_key(run_id: str) -> str:
        """Return the isolated Redis stream key for a synthetic run."""
        if not run_id or not run_id.strip():
            raise ValueError("run_id must be a non-empty string")
        return f"{settings.redis_stream_key}:synthetic:{run_id.strip()}"

    @staticmethod
    def synthetic_consumer_group(run_id: str) -> str:
        """Return the isolated Redis consumer group name for a synthetic run."""
        if not run_id or not run_id.strip():
            raise ValueError("run_id must be a non-empty string")
        return f"{settings.redis_stream_group}:synthetic:{run_id.strip()}"

    @staticmethod
    async def ensure_synthetic_agents(
        db: AsyncSession,
        run_id: str,
        seed: int,
        base_created_at: datetime,
    ) -> dict[str, uuid.UUID]:
        """Idempotently register synthetic Agent rows for all archetype variants in *run_id*.

        Args:
            db: Async database session.
            run_id: Explicit synthetic run identifier.
            seed: Deterministic seed for agent UUIDs.
            base_created_at: Creation timestamp (earlier than earliest simulated execution).

        Returns:
            Mapping of `agent_key` (e.g. ``"langgraph-0"``) to registered `agent_id`.
        """
        if not run_id or not run_id.strip():
            raise ValueError("run_id must be a non-empty string")

        created_utc = (
            base_created_at.replace(tzinfo=UTC)
            if base_created_at.tzinfo is None
            else base_created_at.astimezone(UTC)
        )
        agent_map: dict[str, uuid.UUID] = {}

        for archetype, profile in ARCHETYPE_PROFILES.items():
            for variant_idx in range(profile.variant_count):
                agent_key = f"{archetype}-{variant_idx}"
                agent_name = f"sim-{run_id}-{agent_key}"

                existing = (
                    await db.execute(select(Agent).where(Agent.name == agent_name))
                ).scalar_one_or_none()
                if existing is not None:
                    agent_map[agent_key] = existing.agent_id
                    continue

                # Deterministic UUID derived from (run_id, agent_key, seed)
                agent_uuid = uuid.uuid5(uuid.NAMESPACE_DNS, f"{run_id}:{seed}:{agent_key}")
                agent = Agent(
                    agent_id=agent_uuid,
                    name=agent_name,
                    type=archetype,
                    config={
                        "synthetic": True,
                        "dataset_run_id": run_id,
                        "expected_steps": profile.expected_steps + variant_idx,
                        "timeout_ms": profile.timeout_ms,
                        "max_retries": profile.max_retries,
                    },
                    created_at=created_utc,
                    updated_at=created_utc,
                )
                db.add(agent)
                agent_map[agent_key] = agent_uuid

        await db.commit()
        return agent_map

    @staticmethod
    async def persist_and_stream_batch(
        db: AsyncSession,
        executions: list[MultiAgentSimulatedExecution],
        producer: StreamProducer,
        consumer: StreamConsumer,
    ) -> tuple[int, int]:
        """Persist a batch of simulated executions and stream telemetry via Redis Streams.

        Args:
            db: Async database session.
            executions: Batch of MultiAgentSimulatedExecution records.
            producer: Redis Streams producer.
            consumer: Redis Streams consumer.

        Returns:
            Tuple of (persisted_executions_count, consumed_telemetry_events_count).
        """
        if not executions:
            return 0, 0

        all_events = []
        for sim in executions:
            db.add(
                Execution(
                    execution_id=sim.execution_id,
                    agent_id=sim.agent_id,
                    task_id=sim.task_id,
                    status=sim.status,
                    started_at=sim.started_at,
                    completed_at=sim.completed_at,
                    error_message=sim.error_message,
                    outcome=sim.outcome,
                )
            )
            for step in sim.steps:
                db.add(
                    ExecutionStep(
                        step_id=step.step_id,
                        execution_id=sim.execution_id,
                        step_number=step.step_number,
                        step_type=step.step_type,
                        input=step.input,
                        output=step.output,
                        latency_ms=step.latency_ms,
                        started_at=step.started_at,
                    )
                )
                for tc in step.tool_calls:
                    db.add(
                        ToolCall(
                            tool_call_id=tc.tool_call_id,
                            execution_id=sim.execution_id,
                            step_id=step.step_id,
                            tool_name=tc.tool_name,
                            arguments=tc.arguments,
                            response=tc.response,
                            latency_ms=tc.latency_ms,
                            success=tc.success,
                            error_message=tc.error_message,
                            called_at=tc.called_at,
                        )
                    )

            # Generate telemetry events using the existing TelemetryGenerator
            # Note: for 'running' executions with completed_at=None, TelemetryGenerator
            # expects a datetime for execution_end; skip execution_end if still running.
            if sim.completed_at is not None:
                all_events.extend(TelemetryGenerator.generate_events_for_execution(sim))  # type: ignore[arg-type]

        await db.commit()

        consumed_total = 0
        if all_events:
            await producer.publish_batch(all_events)
            await consumer.ensure_consumer_group()
            # Drain all events published for this batch
            while True:
                consumed = await consumer.consume_batch(db=db, count=200, block_ms=100)
                consumed_total += consumed
                if consumed == 0:
                    break

        return len(executions), consumed_total

    @staticmethod
    async def cleanup_synthetic_run(
        db: AsyncSession,
        run_id: str,
        redis_client: Any = None,
    ) -> CleanupResult:
        """Transactionally delete ONLY records belonging to the explicit *run_id*.

        Args:
            db: Async database session.
            run_id: Explicit synthetic run identifier (required; empty rejected).

        Returns:
            CleanupResult detailing deleted telemetry events, executions, and agents.

        Raises:
            ValueError: If run_id is empty or whitespace.
        """
        if not run_id or not run_id.strip():
            raise ValueError("Explicit non-empty run_id is required for synthetic cleanup")

        clean_run_id = run_id.strip()

        agent_rows = (
            await db.execute(
                select(Agent.agent_id).where(
                    Agent.config["synthetic"].astext == "true",
                    Agent.config["dataset_run_id"].astext == clean_run_id,
                )
            )
        ).scalars().all()

        if not agent_rows:
            return CleanupResult(
                run_id=clean_run_id,
                deleted_telemetry_events=0,
                deleted_executions=0,
                deleted_agents=0,
            )

        exec_rows = (
            await db.execute(
                select(Execution.execution_id).where(Execution.agent_id.in_(agent_rows))
            )
        ).scalars().all()

        deleted_tel = 0
        deleted_execs = 0
        if exec_rows:
            for idx in range(0, len(exec_rows), 5000):
                chunk = exec_rows[idx : idx + 5000]
                tel_res = await db.execute(
                    delete(TelemetryEvent).where(TelemetryEvent.execution_id.in_(chunk))
                )
                deleted_tel += int(tel_res.rowcount or 0)

                exec_res = await db.execute(
                    delete(Execution).where(Execution.execution_id.in_(chunk))
                )
                deleted_execs += int(exec_res.rowcount or 0)

        agent_res = await db.execute(delete(Agent).where(Agent.agent_id.in_(agent_rows)))
        deleted_agents = int(agent_res.rowcount or 0)
        await db.commit()

        if redis_client is not None:
            await redis_client.delete(SyntheticRunManager.synthetic_stream_key(clean_run_id))

        return CleanupResult(
            run_id=clean_run_id,
            deleted_telemetry_events=deleted_tel,
            deleted_executions=deleted_execs,
            deleted_agents=deleted_agents,
        )

