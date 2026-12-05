"""Service mapping framework-neutral agent events to Execution, Step, ToolCall, and Telemetry."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.redaction import sanitize_metadata, sanitize_text
from app.db.models.agent_credential import AgentCredential, AgentEventReceipt
from app.db.models.execution import Execution, ExecutionStep, ToolCall
from app.db.models.telemetry import TelemetryEvent
from app.schemas.agent_schemas import (
    AgentEventBatchIngestRequest,
    AgentEventBatchIngestResponse,
    AgentEventIngestItem,
)
from app.schemas.telemetry_schemas import TelemetryEventCreate
from app.services.prediction.shadow_stream_worker import ShadowStreamProducer
from app.services.telemetry.stream_producer import StreamProducer

logger = logging.getLogger(__name__)

_ALLOWED_STEP_TYPES: frozenset[str] = frozenset(
    {"plan", "retrieve", "generate", "validate", "tool_call", "aggregate", "reflect", "finalize"}
)

_TERMINAL_EXECUTION_STATUSES: frozenset[str] = frozenset(
    {"succeeded", "failed", "cancelled", "timeout"}
)

_EVENT_TYPE_TO_TELEMETRY: dict[str, tuple[str, str]] = {
    "execution.started": ("execution_start", "info"),
    "execution.completed": ("execution_end", "info"),
    "execution.failed": ("execution_end", "error"),
    "step.started": ("step_start", "info"),
    "step.completed": ("step_end", "info"),
    "step.failed": ("error_raised", "error"),
    "tool.started": ("step_start", "info"),
    "tool.completed": ("step_end", "info"),
    "tool.failed": ("error_raised", "error"),
    "llm.requested": ("token_count", "info"),
    "llm.completed": ("token_count", "info"),
    "llm.failed": ("error_raised", "error"),
    "retry.started": ("tool_retry", "warning"),
    "retry.completed": ("tool_retry", "info"),
}


def _to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _normalize_step_type(raw_step_type: Any) -> str:
    if isinstance(raw_step_type, str) and raw_step_type.strip().lower() in _ALLOWED_STEP_TYPES:
        return raw_step_type.strip().lower()
    return "plan"


class AgentEventIngestionService:
    """Persists authenticated framework-neutral agent events idempotently."""

    @staticmethod
    async def ingest_batch(
        payload: AgentEventBatchIngestRequest,
        credential: AgentCredential,
        db: AsyncSession,
    ) -> AgentEventBatchIngestResponse:
        """Validate ownership, deduplicate by event_id, persist entities, and enqueue checkpoints."""
        if len(payload.events) > settings.agent_ingest_max_batch_size:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=f"Batch exceeds max size of {settings.agent_ingest_max_batch_size} events",
            )

        for ev in payload.events:
            if ev.agent_id is not None and ev.agent_id != credential.agent_id:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Agent ID spoofing rejected: credential does not own target agent_id",
                )

        ordered_events = sorted(
            payload.events,
            key=lambda e: (str(e.execution_id), e.sequence_number, _to_utc(e.timestamp)),
        )

        accepted = 0
        duplicates = 0
        telemetry_rows: list[dict[str, Any]] = []
        telemetry_stream_events: list[TelemetryEventCreate] = []
        checkpoint_candidates: set[uuid.UUID] = set()
        touched_executions: set[uuid.UUID] = set()

        try:
            for ev in ordered_events:
                existing_exec = await db.get(Execution, ev.execution_id)
                if existing_exec is not None and existing_exec.agent_id != credential.agent_id:
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="Execution belongs to a different agent",
                    )

                receipt_stmt = (
                    pg_insert(AgentEventReceipt)
                    .values(
                        event_id=ev.event_id,
                        agent_id=credential.agent_id,
                        execution_id=ev.execution_id,
                        event_type=ev.event_type,
                        received_at=datetime.now(UTC),
                    )
                    .on_conflict_do_nothing(index_elements=["event_id"])
                    .returning(AgentEventReceipt.event_id)
                )
                receipt_res = await db.execute(receipt_stmt)
                if receipt_res.scalar_one_or_none() is None:
                    duplicates += 1
                    continue

                accepted += 1
                touched_executions.add(ev.execution_id)

                sanitized_meta = sanitize_metadata(ev.metadata)
                if not isinstance(sanitized_meta, dict):
                    sanitized_meta = {}
                sanitized_err = sanitize_text(ev.error_message)
                ev_ts = _to_utc(ev.timestamp)

                execution = await AgentEventIngestionService._ensure_execution(
                    ev=ev,
                    ev_ts=ev_ts,
                    agent_id=credential.agent_id,
                    sanitized_meta=sanitized_meta,
                    sanitized_err=sanitized_err,
                    existing_exec=existing_exec,
                    db=db,
                )

                if ev.event_type.startswith("step."):
                    await AgentEventIngestionService._apply_step_event(
                        ev=ev,
                        ev_ts=ev_ts,
                        sanitized_meta=sanitized_meta,
                        db=db,
                    )
                    if ev.event_type in ("step.completed", "step.failed") and (
                        execution.status == "running"
                    ):
                        checkpoint_candidates.add(ev.execution_id)

                elif ev.event_type.startswith("tool."):
                    await AgentEventIngestionService._apply_tool_event(
                        ev=ev,
                        ev_ts=ev_ts,
                        sanitized_meta=sanitized_meta,
                        sanitized_err=sanitized_err,
                        db=db,
                    )

                tel_type, tel_severity = _EVENT_TYPE_TO_TELEMETRY.get(
                    ev.event_type, ("step_end", "info")
                )
                tel_payload = {
                    **sanitized_meta,
                    "source": "agent_sdk",
                    "sdk_event_type": ev.event_type,
                    "schema_version": ev.schema_version,
                    "trace_id": ev.trace_id,
                    "span_id": ev.span_id,
                    "parent_span_id": ev.parent_span_id,
                    "sequence_number": ev.sequence_number,
                }
                if ev.tool_name:
                    tel_payload["tool_name"] = ev.tool_name
                if ev.duration_ms is not None:
                    tel_payload["duration_ms"] = ev.duration_ms
                if sanitized_err:
                    tel_payload["error_message"] = sanitized_err

                telemetry_rows.append(
                    {
                        "event_id": ev.event_id,
                        "created_at": ev_ts,
                        "execution_id": ev.execution_id,
                        "event_type": tel_type,
                        "payload": tel_payload,
                        "severity": tel_severity,
                    }
                )
                telemetry_stream_events.append(
                    TelemetryEventCreate(
                        event_id=ev.event_id,
                        execution_id=ev.execution_id,
                        event_type=tel_type,  # type: ignore[arg-type]
                        payload=tel_payload,
                        severity=tel_severity,  # type: ignore[arg-type]
                        created_at=ev_ts,
                    )
                )

            if telemetry_rows:
                tel_stmt = (
                    pg_insert(TelemetryEvent)
                    .values(telemetry_rows)
                    .on_conflict_do_nothing(index_elements=["event_id", "created_at"])
                )
                await db.execute(tel_stmt)

            await db.commit()
        except HTTPException:
            await db.rollback()
            raise
        except Exception:
            await db.rollback()
            raise

        # Best-effort publish to Redis Streams & shadow checkpoints after DB commit
        if telemetry_stream_events:
            producer = StreamProducer()
            try:
                await producer.publish_batch(telemetry_stream_events)
            except Exception as exc:
                logger.warning("Failed to publish agent telemetry to Redis Stream: %s", exc)
            finally:
                await producer.close()

        checkpoints_enqueued = 0
        if checkpoint_candidates:
            shadow_producer = ShadowStreamProducer()
            try:
                for exec_id in checkpoint_candidates:
                    step_count_res = await db.execute(
                        select(func.count())
                        .select_from(ExecutionStep)
                        .where(ExecutionStep.execution_id == exec_id)
                    )
                    if int(step_count_res.scalar_one() or 0) >= 2:
                        entry = await shadow_producer.enqueue_checkpoint(exec_id, "early_step_2")
                        if entry is not None:
                            checkpoints_enqueued += 1
            except Exception as exc:
                logger.warning("Failed to enqueue in-flight shadow checkpoint: %s", exc)
            finally:
                await shadow_producer.close()

        return AgentEventBatchIngestResponse(
            accepted=accepted,
            duplicates=duplicates,
            shadow_checkpoints_enqueued=checkpoints_enqueued,
            execution_ids=sorted(touched_executions, key=str),
        )

    @staticmethod
    async def _ensure_execution(
        ev: AgentEventIngestItem,
        ev_ts: datetime,
        agent_id: uuid.UUID,
        sanitized_meta: dict[str, Any],
        sanitized_err: str | None,
        existing_exec: Execution | None,
        db: AsyncSession,
    ) -> Execution:
        exec_row = existing_exec
        if exec_row is None:
            task_id = str(sanitized_meta.get("task_id") or f"task-{ev.execution_id.hex[:12]}")
            exec_row = Execution(
                execution_id=ev.execution_id,
                agent_id=agent_id,
                task_id=task_id[:255],
                status="running",
                started_at=ev_ts,
            )
            db.add(exec_row)
            await db.flush()

        if ev.event_type == "execution.started":
            if ev_ts < exec_row.started_at:
                exec_row.started_at = ev_ts
            if exec_row.status not in _TERMINAL_EXECUTION_STATUSES:
                exec_row.status = "running"
        elif ev.event_type == "execution.completed":
            exec_row.status = "succeeded"
            exec_row.completed_at = max(ev_ts, exec_row.started_at)
            exec_row.outcome = sanitized_meta
        elif ev.event_type == "execution.failed":
            exec_row.status = "failed"
            exec_row.completed_at = max(ev_ts, exec_row.started_at)
            exec_row.error_message = sanitized_err or ev.error_type or "Execution failed"
            exec_row.outcome = sanitized_meta

        return exec_row

    @staticmethod
    async def _apply_step_event(
        ev: AgentEventIngestItem,
        ev_ts: datetime,
        sanitized_meta: dict[str, Any],
        db: AsyncSession,
    ) -> None:
        raw_num = sanitized_meta.get("step_number")
        step_number = (
            raw_num
            if isinstance(raw_num, int) and not isinstance(raw_num, bool) and raw_num >= 1
            else max(1, ev.sequence_number + 1)
        )
        step_type = _normalize_step_type(sanitized_meta.get("step_type"))

        res = await db.execute(
            select(ExecutionStep).where(
                ExecutionStep.execution_id == ev.execution_id,
                ExecutionStep.step_number == step_number,
            )
        )
        step = res.scalar_one_or_none()
        if step is None:
            step = ExecutionStep(
                step_id=ev.step_id or uuid.uuid4(),
                execution_id=ev.execution_id,
                step_number=step_number,
                step_type=step_type,
                input=sanitized_meta.get("input") if isinstance(sanitized_meta.get("input"), dict) else None,
                started_at=ev_ts,
            )
            db.add(step)
            await db.flush()

        if ev.event_type in ("step.completed", "step.failed"):
            if ev.duration_ms is not None:
                step.latency_ms = max(0, ev.duration_ms)
            if isinstance(sanitized_meta.get("output"), dict):
                step.output = sanitized_meta["output"]
            elif ev.event_type == "step.failed":
                step.output = {"error": ev.error_message or ev.error_type or "step_failed"}

    @staticmethod
    async def _apply_tool_event(
        ev: AgentEventIngestItem,
        ev_ts: datetime,
        sanitized_meta: dict[str, Any],
        sanitized_err: str | None,
        db: AsyncSession,
    ) -> None:
        tool_name = (ev.tool_name or str(sanitized_meta.get("tool_name") or "unknown_tool"))[:255]
        tool_call_id = uuid.uuid5(ev.execution_id, f"{ev.span_id}:{tool_name}")

        step_fk: uuid.UUID | None = None
        if ev.step_id is not None:
            step_obj = await db.get(ExecutionStep, ev.step_id)
            if step_obj is not None and step_obj.execution_id == ev.execution_id:
                step_fk = step_obj.step_id

        tc = await db.get(ToolCall, tool_call_id)
        if tc is None:
            tc = ToolCall(
                tool_call_id=tool_call_id,
                execution_id=ev.execution_id,
                step_id=step_fk,
                tool_name=tool_name,
                arguments=(
                    sanitized_meta.get("arguments")
                    if isinstance(sanitized_meta.get("arguments"), dict)
                    else None
                ),
                success=True,
                called_at=ev_ts,
            )
            db.add(tc)
            await db.flush()

        if ev.event_type == "tool.completed":
            tc.success = True
            if ev.duration_ms is not None:
                tc.latency_ms = max(0, ev.duration_ms)
            if isinstance(sanitized_meta.get("response"), dict):
                tc.response = sanitized_meta["response"]
        elif ev.event_type == "tool.failed":
            tc.success = False
            tc.error_message = sanitized_err or ev.error_type or "Tool execution failed"
            if ev.duration_ms is not None:
                tc.latency_ms = max(0, ev.duration_ms)
