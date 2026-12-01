"""Evidence Collection & Sanitization Service for Root Cause Analysis.

Collects traceable evidence from executions, steps, tool calls, telemetry events,
agent history, and shadow predictions while strictly enforcing point-in-time
cutoffs for predictive RCA and sanitizing secrets/raw prompts.
"""

from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.agent import Agent
from app.db.models.execution import Execution, ExecutionStep, ToolCall
from app.db.models.shadow_prediction import ShadowPrediction
from app.db.models.telemetry import TelemetryEvent
from app.ml.checkpoints.checkpoint_feature_builder import (
    CheckpointExecutionRecord,
    CheckpointStepRecord,
    CheckpointTelemetryRecord,
    CheckpointToolCallRecord,
    extract_live_checkpoint_features,
)
from app.ml.feature_pipeline import AgentRecord
from app.schemas.rca_schemas import AnalysisType, EvidenceItem, TimelineEntry

_SECRET_PATTERN = re.compile(
    r"(bearer\s+[A-Za-z0-9\-._~+/]+=*|sk-[A-Za-z0-9]{12,}|"
    r"(?:api[_-]?key|token|password|secret)\s*[:=]\s*['\"]?[^\s'\"]+)",
    re.IGNORECASE,
)


def sanitize_text(text: str | None, max_len: int = 240) -> str:
    """Redact secrets/tokens and strip control characters from untrusted log text."""
    if not text:
        return ""
    cleaned = _SECRET_PATTERN.sub("[REDACTED]", str(text))
    cleaned = re.sub(r"[\r\n\t]+", " ", cleaned).strip()
    return cleaned[:max_len]


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


@dataclass
class EvidenceBundle:
    """Complete evidence package collected for an RCA investigation."""

    execution_id: uuid.UUID
    agent_id: uuid.UUID | None
    analysis_type: AnalysisType
    cutoff_at: datetime | None
    execution_status_observed: str
    agent_type: str
    evidence_items: list[EvidenceItem] = field(default_factory=list)
    timeline: list[TimelineEntry] = field(default_factory=list)
    missing_evidence: list[str] = field(default_factory=list)
    checkpoint_features: dict[str, float | int] = field(default_factory=dict)
    prediction_summary: dict[str, Any] | None = None
    first_failure_timestamp: datetime | None = None
    collection_duration_ms: float = 0.0
    # Structured counts for deterministic Layer 1 rules
    step_count: int = 0
    failed_step_numbers: list[int] = field(default_factory=list)
    max_step_latency_ms: float = 0.0
    tool_call_count: int = 0
    tool_failure_count: int = 0
    tool_timeout_count: int = 0
    tool_retry_count: int = 0
    error_event_count: int = 0
    warning_event_count: int = 0
    tokens_consumed: int = 0
    observed_error_messages: list[str] = field(default_factory=list)
    observed_failed_tools: list[str] = field(default_factory=list)
    observed_event_types: set[str] = field(default_factory=set)

    @property
    def valid_evidence_ids(self) -> set[str]:
        return {item.evidence_id for item in self.evidence_items}


class EvidenceCollector:
    """Collects point-in-time-safe, traceable evidence for confirmed and predictive RCA."""

    @staticmethod
    async def collect_evidence(
        execution_id: uuid.UUID,
        db: AsyncSession,
        analysis_type: AnalysisType = "confirmed",
        cutoff_time: datetime | None = None,
        prediction_id: uuid.UUID | None = None,
    ) -> EvidenceBundle | None:
        """Collect sanitized evidence from PostgreSQL for *execution_id*.

        For ``predictive`` RCA, enforces ``cutoff_time`` strictly across steps,
        tool calls, and telemetry events, and never reads terminal execution
        outcomes if ``completed_at > cutoff_time`` or while running.
        """
        t0 = time.perf_counter()
        execution = await db.get(Execution, execution_id)
        if execution is None or execution.started_at is None:
            return None

        agent = await db.get(Agent, execution.agent_id)
        agent_type = agent.type if agent is not None else "unknown"

        shadow_pred: ShadowPrediction | None = None
        if prediction_id is not None:
            shadow_pred = await db.get(ShadowPrediction, prediction_id)
            if shadow_pred is not None and cutoff_time is None:
                cutoff_time = shadow_pred.checkpoint_timestamp

        if analysis_type == "predictive" and cutoff_time is None:
            # Fallback to latest shadow prediction for this execution if any
            shadow_pred = (
                await db.execute(
                    select(ShadowPrediction)
                    .where(ShadowPrediction.execution_id == execution_id)
                    .order_by(ShadowPrediction.checkpoint_timestamp.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if shadow_pred is not None:
                cutoff_time = shadow_pred.checkpoint_timestamp

        cutoff_utc = _ensure_utc(cutoff_time) if cutoff_time is not None else None

        # Never leak terminal execution status into predictive RCA
        observed_status = (
            "in_flight"
            if analysis_type == "predictive"
            and (execution.completed_at is None or (cutoff_utc and _ensure_utc(execution.completed_at) > cutoff_utc))
            else execution.status
        )

        bundle = EvidenceBundle(
            execution_id=execution_id,
            agent_id=execution.agent_id,
            analysis_type=analysis_type,
            cutoff_at=cutoff_utc,
            execution_status_observed=observed_status,
            agent_type=agent_type,
        )

        # Fetch raw DB rows
        step_rows = (
            await db.execute(
                select(ExecutionStep)
                .where(ExecutionStep.execution_id == execution_id)
                .order_by(ExecutionStep.step_number.asc())
            )
        ).scalars().all()
        tc_rows = (
            await db.execute(
                select(ToolCall)
                .where(ToolCall.execution_id == execution_id)
                .order_by(ToolCall.called_at.asc())
            )
        ).scalars().all()
        ev_rows = (
            await db.execute(
                select(TelemetryEvent)
                .where(TelemetryEvent.execution_id == execution_id)
                .order_by(TelemetryEvent.created_at.asc())
            )
        ).scalars().all()

        # Execution metadata evidence (without leaking future terminal status in predictive mode)
        started_utc = _ensure_utc(execution.started_at)
        bundle.evidence_items.append(
            EvidenceItem(
                evidence_id="ev_exec_start",
                evidence_type="execution_metadata",
                source_table="executions",
                source_record_id=str(execution.execution_id),
                timestamp=started_utc,
                field_or_observation="execution.started_at",
                summary=f"Execution started for agent_type={agent_type}, observed_status={observed_status}",
                available_at_cutoff=True,
                relation_to_failure="context",
            )
        )

        if analysis_type == "confirmed" and execution.error_message:
            err_clean = sanitize_text(execution.error_message)
            bundle.observed_error_messages.append(err_clean)
            err_ts = _ensure_utc(execution.completed_at) if execution.completed_at else started_utc
            bundle.evidence_items.append(
                EvidenceItem(
                    evidence_id="ev_exec_error",
                    evidence_type="execution_error",
                    source_table="executions",
                    source_record_id=str(execution.execution_id),
                    timestamp=err_ts,
                    field_or_observation="execution.error_message",
                    summary=f"Execution terminal error ({execution.status}): {err_clean}",
                    available_at_cutoff=True,
                    relation_to_failure="at_failure",
                )
            )

        # Identify first failure timestamp in confirmed mode for pre/post tagging
        first_fail_ts: datetime | None = None
        if analysis_type == "confirmed":
            for tc in tc_rows:
                if not tc.success:
                    tc_ts = _ensure_utc(tc.called_at) + timedelta(milliseconds=tc.latency_ms or 0)
                    if first_fail_ts is None or tc_ts < first_fail_ts:
                        first_fail_ts = tc_ts
            for ev in ev_rows:
                if ev.severity in ("error", "critical"):
                    ev_ts = _ensure_utc(ev.created_at)
                    if first_fail_ts is None or ev_ts < first_fail_ts:
                        first_fail_ts = ev_ts
        bundle.first_failure_timestamp = first_fail_ts

        def _relation(ts: datetime) -> str:
            if analysis_type == "predictive":
                return "in_flight_checkpoint"
            if first_fail_ts is None:
                return "context"
            if ts < first_fail_ts:
                return "pre_failure"
            if abs((ts - first_fail_ts).total_seconds()) <= 0.05:
                return "at_failure"
            return "post_failure"

        # Filter & add steps
        filtered_steps: list[ExecutionStep] = []
        for s in step_rows:
            s_start = _ensure_utc(s.started_at)
            s_end = s_start + timedelta(milliseconds=s.latency_ms) if s.latency_ms is not None else s_start
            if cutoff_utc is not None and s_end > cutoff_utc:
                continue
            filtered_steps.append(s)
            bundle.step_count += 1
            if s.latency_ms is not None:
                bundle.max_step_latency_ms = max(bundle.max_step_latency_ms, float(s.latency_ms))
            out_dict = s.output if isinstance(s.output, dict) else {}
            step_err = out_dict.get("error") or out_dict.get("error_message")
            if step_err:
                bundle.failed_step_numbers.append(s.step_number)
            ev_id = f"ev_step_{s.step_number}"
            summary = (
                f"Step {s.step_number} ({s.step_type}) latency={s.latency_ms}ms"
                + (f", err={sanitize_text(str(step_err))}" if step_err else "")
            )
            bundle.evidence_items.append(
                EvidenceItem(
                    evidence_id=ev_id,
                    evidence_type="execution_step",
                    source_table="execution_steps",
                    source_record_id=str(s.step_id),
                    timestamp=s_end,
                    field_or_observation=f"step_{s.step_number}",
                    summary=summary,
                    available_at_cutoff=True,
                    relation_to_failure=_relation(s_end),  # type: ignore[arg-type]
                )
            )
            bundle.timeline.append(
                TimelineEntry(
                    timestamp=s_end,
                    source=f"step_{s.step_number}:{s.step_type}",
                    summary=summary,
                    evidence_id=ev_id,
                )
            )

        # Filter & add tool calls
        filtered_tcs: list[ToolCall] = []
        for idx, tc in enumerate(tc_rows, start=1):
            tc_called = _ensure_utc(tc.called_at)
            tc_avail = tc_called + timedelta(milliseconds=tc.latency_ms or 0)
            if cutoff_utc is not None and tc_avail > cutoff_utc:
                continue
            filtered_tcs.append(tc)
            bundle.tool_call_count += 1
            if not tc.success:
                bundle.tool_failure_count += 1
                bundle.observed_failed_tools.append(tc.tool_name)
                if tc.error_message:
                    clean_err = sanitize_text(tc.error_message)
                    bundle.observed_error_messages.append(clean_err)
                    if "timeout" in clean_err.lower():
                        bundle.tool_timeout_count += 1
            ev_id = f"ev_tool_{idx}"
            summary = (
                f"Tool '{tc.tool_name}' success={tc.success} latency={tc.latency_ms}ms"
                + (f" error='{sanitize_text(tc.error_message)}'" if tc.error_message else "")
            )
            bundle.evidence_items.append(
                EvidenceItem(
                    evidence_id=ev_id,
                    evidence_type="tool_call",
                    source_table="tool_calls",
                    source_record_id=str(tc.tool_call_id),
                    timestamp=tc_avail,
                    field_or_observation=f"tool_call.{tc.tool_name}",
                    summary=summary,
                    available_at_cutoff=True,
                    relation_to_failure=_relation(tc_avail),  # type: ignore[arg-type]
                )
            )
            bundle.timeline.append(
                TimelineEntry(
                    timestamp=tc_avail,
                    source=f"tool:{tc.tool_name}",
                    summary=summary,
                    evidence_id=ev_id,
                )
            )

        # Filter & add telemetry events
        filtered_evs: list[TelemetryEvent] = []
        for idx, ev in enumerate(ev_rows, start=1):
            ev_ts = _ensure_utc(ev.created_at)
            if cutoff_utc is not None and ev_ts > cutoff_utc:
                continue
            filtered_evs.append(ev)
            bundle.observed_event_types.add(ev.event_type)
            if ev.event_type == "tool_retry":
                bundle.tool_retry_count += 1
            if ev.severity in ("error", "critical"):
                bundle.error_event_count += 1
            elif ev.severity == "warning":
                bundle.warning_event_count += 1
            payload = ev.payload if isinstance(ev.payload, dict) else {}
            if ev.event_type == "token_count" and isinstance(payload.get("total_tokens"), int):
                bundle.tokens_consumed += int(payload["total_tokens"])
            if payload.get("error"):
                bundle.observed_error_messages.append(sanitize_text(str(payload["error"])))

            if ev.severity in ("warning", "error", "critical") or ev.event_type in (
                "tool_retry",
                "error",
                "step_failed",
            ):
                ev_id = f"ev_telem_{idx}"
                summary = (
                    f"Telemetry '{ev.event_type}' severity={ev.severity}"
                    + (
                        f" msg='{sanitize_text(str(payload.get('error') or payload.get('reason') or ''))}'"
                        if (payload.get("error") or payload.get("reason"))
                        else ""
                    )
                )
                bundle.evidence_items.append(
                    EvidenceItem(
                        evidence_id=ev_id,
                        evidence_type="telemetry_event",
                        source_table="telemetry_events",
                        source_record_id=str(ev.event_id),
                        timestamp=ev_ts,
                        field_or_observation=f"telemetry.{ev.event_type}",
                        summary=summary,
                        available_at_cutoff=True,
                        relation_to_failure=_relation(ev_ts),  # type: ignore[arg-type]
                    )
                )
                bundle.timeline.append(
                    TimelineEntry(
                        timestamp=ev_ts,
                        source=f"telemetry:{ev.event_type}",
                        summary=summary,
                        evidence_id=ev_id,
                    )
                )

        # Shadow prediction evidence (when available)
        if shadow_pred is not None:
            bundle.prediction_summary = {
                "prediction_id": str(shadow_pred.prediction_id),
                "checkpoint_policy": shadow_pred.checkpoint_policy,
                "checkpoint_step": shadow_pred.checkpoint_step,
                "calibrated_probability": shadow_pred.calibrated_probability,
                "threshold": shadow_pred.threshold,
                "alert_decision": shadow_pred.alert_decision,
                "model_version": shadow_pred.model_version,
            }
            bundle.evidence_items.append(
                EvidenceItem(
                    evidence_id="ev_shadow_pred",
                    evidence_type="shadow_prediction",
                    source_table="shadow_predictions",
                    source_record_id=str(shadow_pred.prediction_id),
                    timestamp=_ensure_utc(shadow_pred.checkpoint_timestamp),
                    field_or_observation="calibrated_probability",
                    summary=(
                        f"Shadow prediction ({shadow_pred.checkpoint_policy}, step={shadow_pred.checkpoint_step}): "
                        f"calibrated_prob={shadow_pred.calibrated_probability}, threshold={shadow_pred.threshold}, "
                        f"alert={shadow_pred.alert_decision}, model={shadow_pred.model_version}"
                    ),
                    available_at_cutoff=True,
                    relation_to_failure="in_flight_checkpoint",
                )
            )
            # Reconstruct point-in-time checkpoint features at cutoff_time
            agent_rec = (
                AgentRecord(
                    agent_id=str(agent.agent_id),
                    type=agent.type,
                    config=agent.config or {},
                    created_at=agent.created_at,
                )
                if agent is not None
                else None
            )
            extracted = extract_live_checkpoint_features(
                execution=CheckpointExecutionRecord(
                    execution_id=str(execution.execution_id),
                    agent_id=str(execution.agent_id),
                    task_id=execution.task_id,
                    status="running" if analysis_type == "predictive" else execution.status,
                    started_at=execution.started_at,
                    completed_at=None if analysis_type == "predictive" else execution.completed_at,
                ),
                agent=agent_rec,
                steps=[
                    CheckpointStepRecord(
                        step_id=str(s.step_id),
                        execution_id=str(s.execution_id),
                        step_number=s.step_number,
                        step_type=s.step_type,
                        latency_ms=s.latency_ms,
                        started_at=s.started_at,
                    )
                    for s in filtered_steps
                ],
                tool_calls=[
                    CheckpointToolCallRecord(
                        execution_id=str(t.execution_id),
                        agent_id=str(execution.agent_id),
                        step_id=str(t.step_id) if t.step_id else None,
                        tool_name=t.tool_name,
                        latency_ms=t.latency_ms,
                        success=t.success,
                        error_message=t.error_message,
                        called_at=t.called_at,
                    )
                    for t in filtered_tcs
                ],
                telemetry_events=[
                    CheckpointTelemetryRecord(
                        execution_id=str(e.execution_id),
                        agent_id=str(execution.agent_id),
                        event_type=e.event_type,
                        severity=e.severity,
                        payload=e.payload or {},
                        created_at=e.created_at,
                        ingested_at=None,
                    )
                    for e in filtered_evs
                ],
                prior_agent_executions=[],
                prior_agent_tool_calls=[],
                concurrent_executions_at_t=0,
                checkpoint_policy=shadow_pred.checkpoint_policy,
            )
            if extracted is not None:
                bundle.checkpoint_features = extracted[0]

        # Missing evidence disclosures
        bundle.missing_evidence.append(
            "telemetry_events lacks an ingested_at column; event ordering uses created_at <= cutoff."
        )
        if not filtered_tcs:
            bundle.missing_evidence.append("No completed tool calls observed before cutoff.")
        if not filtered_evs:
            bundle.missing_evidence.append("No telemetry events observed before cutoff.")

        bundle.timeline.sort(key=lambda entry: entry.timestamp)
        bundle.collection_duration_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        return bundle

