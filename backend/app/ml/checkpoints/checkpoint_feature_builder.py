"""In-Flight Checkpoint Feature Builder.

Extracts point-in-time-safe checkpoint snapshots (`early_step_2`, `mid_50pct`)
from execution, step, tool-call, and telemetry records.

Point-in-time rules at checkpoint timestamp T:
- Steps: `step_number <= k` and `step.started_at + step.latency_ms <= T`.
- Tool calls: `tc_available_at <= T` (using `called_at + latency_ms`, or
  `step_end` if `latency_ms is None` and `step_id` is in completed steps `<= k`).
- Telemetry: `created_at <= T` AND (when `ingested_at` is present) `ingested_at <= T`.
  Delayed telemetry with `created_at <= T` but `ingested_at > T` is strictly excluded.
- Pre-start history: uses `completed_at < execution.started_at`.
"""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np
import pandas as pd

from app.ml.checkpoints.checkpoint_contract import (
    AGENT_TYPE_ENCODING,
    ARCHETYPE_DEFAULT_EXPECTED_STEPS,
    CHECKPOINT_FEATURE_COLUMNS,
    CHECKPOINT_FEATURE_SPECS,
    CHECKPOINT_METADATA_COLUMNS,
    ELIGIBLE_STATUSES,
    EXCLUDED_STATUSES,
    FAILURE_STATUSES,
    MIN_HORIZON_MS,
    TARGET_COLUMN,
    assert_no_checkpoint_leakage,
)
from app.ml.feature_pipeline import AgentRecord, _extract_valid_tokens


@dataclass(frozen=True)
class CheckpointExecutionRecord:
    """Normalized execution record with optional audit-only outcome metadata."""

    execution_id: str
    agent_id: str
    task_id: str
    status: str
    started_at: datetime | None
    completed_at: datetime | None
    scenario: str = "unknown"


@dataclass(frozen=True)
class CheckpointStepRecord:
    """Normalized execution step record."""

    step_id: str
    execution_id: str
    step_number: int
    step_type: str
    latency_ms: int | None
    started_at: datetime


@dataclass(frozen=True)
class CheckpointToolCallRecord:
    """Normalized tool call record."""

    execution_id: str
    agent_id: str
    step_id: str | None
    tool_name: str
    latency_ms: int | None
    success: bool
    error_message: str | None
    called_at: datetime


@dataclass(frozen=True)
class CheckpointTelemetryRecord:
    """Normalized telemetry event record with optional ingestion timestamp."""

    execution_id: str
    agent_id: str
    event_type: str
    severity: str
    payload: dict[str, Any]
    created_at: datetime
    ingested_at: datetime | None = None


@dataclass(frozen=True)
class CheckpointExcludedRecord:
    """Audit record for an excluded source execution or checkpoint candidate."""

    execution_id: str
    status: str
    reason: str
    checkpoint_policy: str | None = None


def _ensure_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def deterministic_checkpoint_id(execution_id: str, policy: str, step_number: int) -> str:
    """Return deterministic UUID string for (execution_id, policy, step_number)."""
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{execution_id}:{policy}:{step_number}"))


class CheckpointFeatureBuilder:
    """Builds point-in-time-safe in-flight checkpoint features."""

    def __init__(
        self,
        lookback_days: int = 30,
        min_horizon_ms: int = MIN_HORIZON_MS,
        extraction_cutoff_time: datetime | None = None,
    ) -> None:
        if lookback_days < 1:
            raise ValueError("lookback_days must be >= 1")
        if min_horizon_ms < 0:
            raise ValueError("min_horizon_ms must be >= 0")
        self.lookback_days = lookback_days
        self.min_horizon_ms = min_horizon_ms
        self.extraction_cutoff_time = (
            _ensure_utc(extraction_cutoff_time) if extraction_cutoff_time is not None else None
        )

    def build_dataset(
        self,
        agents: list[AgentRecord],
        executions: list[CheckpointExecutionRecord],
        steps: list[CheckpointStepRecord],
        tool_calls: list[CheckpointToolCallRecord],
        telemetry_events: list[CheckpointTelemetryRecord],
    ) -> tuple[pd.DataFrame, list[CheckpointExcludedRecord], dict[str, Any]]:
        """Build checkpoint DataFrame, exclusion audit list, and coverage stats."""
        assert_no_checkpoint_leakage(CHECKPOINT_FEATURE_COLUMNS)

        agent_map: dict[str, AgentRecord] = {a.agent_id: a for a in agents}
        lookback_delta = timedelta(days=self.lookback_days)
        horizon_delta = timedelta(milliseconds=self.min_horizon_ms)
        one_hour = timedelta(hours=1)

        all_execs_norm: list[tuple[CheckpointExecutionRecord, datetime, datetime | None]] = []
        execs_by_agent: dict[str, list[tuple[CheckpointExecutionRecord, datetime, datetime]]] = {}
        eligible_execs: list[tuple[CheckpointExecutionRecord, datetime, datetime]] = []
        excluded: list[CheckpointExcludedRecord] = []
        seen_exec_ids: set[str] = set()

        source_failure_execs = 0
        for ex in executions:
            if ex.execution_id in seen_exec_ids:
                excluded.append(CheckpointExcludedRecord(ex.execution_id, ex.status, "duplicate_execution_id"))
                continue
            seen_exec_ids.add(ex.execution_id)

            if ex.status in FAILURE_STATUSES:
                source_failure_execs += 1

            if ex.started_at is None:
                excluded.append(CheckpointExcludedRecord(ex.execution_id, ex.status, "missing_started_at"))
                continue

            started_utc = _ensure_utc(ex.started_at)
            completed_utc = _ensure_utc(ex.completed_at) if ex.completed_at is not None else None
            all_execs_norm.append((ex, started_utc, completed_utc))

            if ex.status in EXCLUDED_STATUSES or ex.status not in ELIGIBLE_STATUSES:
                excluded.append(
                    CheckpointExcludedRecord(ex.execution_id, ex.status, f"excluded_status:{ex.status}")
                )
                continue

            if completed_utc is None:
                excluded.append(CheckpointExcludedRecord(ex.execution_id, ex.status, "missing_completed_at"))
                continue

            if completed_utc < started_utc:
                excluded.append(CheckpointExcludedRecord(ex.execution_id, ex.status, "invalid_timestamp_order"))
                continue

            if self.extraction_cutoff_time is not None and completed_utc > self.extraction_cutoff_time:
                excluded.append(
                    CheckpointExcludedRecord(
                        ex.execution_id, ex.status, "completed_after_extraction_cutoff"
                    )
                )
                continue

            eligible_execs.append((ex, started_utc, completed_utc))
            execs_by_agent.setdefault(ex.agent_id, []).append((ex, started_utc, completed_utc))

        # Index steps by execution_id
        steps_by_exec: dict[str, list[tuple[CheckpointStepRecord, datetime, datetime | None]]] = {}
        for st in steps:
            st_start = _ensure_utc(st.started_at)
            st_end = st_start + timedelta(milliseconds=st.latency_ms) if st.latency_ms is not None else None
            steps_by_exec.setdefault(st.execution_id, []).append((st, st_start, st_end))
        for eid in steps_by_exec:
            steps_by_exec[eid].sort(key=lambda item: item[0].step_number)

        # Index tool calls by execution_id and agent_id
        tools_by_exec: dict[str, list[tuple[CheckpointToolCallRecord, datetime, datetime | None]]] = {}
        tools_by_agent: dict[str, list[tuple[CheckpointToolCallRecord, datetime, datetime | None]]] = {}
        exec_completed_map = {ex.execution_id: comp for ex, _, comp in all_execs_norm}
        step_end_map = {st.step_id: st_end for eid_list in steps_by_exec.values() for st, _, st_end in eid_list}

        for tc in tool_calls:
            called_utc = _ensure_utc(tc.called_at)
            if tc.latency_ms is not None:
                avail_utc: datetime | None = called_utc + timedelta(milliseconds=tc.latency_ms)
            elif tc.step_id is not None and tc.step_id in step_end_map:
                avail_utc = step_end_map[tc.step_id]
            else:
                avail_utc = exec_completed_map.get(tc.execution_id)
            tools_by_exec.setdefault(tc.execution_id, []).append((tc, called_utc, avail_utc))
            tools_by_agent.setdefault(tc.agent_id, []).append((tc, called_utc, avail_utc))

        # Index telemetry events by execution_id
        events_by_exec: dict[str, list[tuple[CheckpointTelemetryRecord, datetime, datetime | None]]] = {}
        has_any_ingested_at = False
        for ev in telemetry_events:
            ev_created = _ensure_utc(ev.created_at)
            ev_ingested = _ensure_utc(ev.ingested_at) if ev.ingested_at is not None else None
            if ev_ingested is not None:
                has_any_ingested_at = True
            events_by_exec.setdefault(ev.execution_id, []).append((ev, ev_created, ev_ingested))

        eligible_execs.sort(key=lambda item: (item[1], item[0].execution_id))

        rows: list[dict[str, Any]] = []
        eligible_exec_ids_with_checkpoints: set[str] = set()
        eligible_failure_exec_ids: set[str] = set()

        for ex, started_utc, completed_utc in eligible_execs:
            agent = agent_map.get(ex.agent_id)
            archetype = agent.type if agent is not None else "unknown"
            agent_type_code = AGENT_TYPE_ENCODING.get(archetype, -1)
            config = agent.config if agent is not None and isinstance(agent.config, dict) else {}
            raw_expected = config.get("expected_steps")
            expected_steps = (
                int(raw_expected)
                if isinstance(raw_expected, int) and raw_expected >= 1
                else ARCHETYPE_DEFAULT_EXPECTED_STEPS.get(archetype, 6)
            )

            exec_steps = steps_by_exec.get(ex.execution_id, [])
            if not exec_steps:
                excluded.append(
                    CheckpointExcludedRecord(ex.execution_id, ex.status, "no_execution_steps")
                )
                continue

            # Pre-start historical context (strictly before execution.started_at)
            window_start = started_utc - lookback_delta
            prior_execs = [
                p_ex
                for p_ex, p_start, p_end in execs_by_agent.get(ex.agent_id, [])
                if p_ex.execution_id != ex.execution_id
                and p_end < started_utc
                and p_start >= window_start
            ]
            hist_agent_failure_rate = (
                sum(1 for p in prior_execs if p.status in FAILURE_STATUSES) / len(prior_execs)
                if prior_execs
                else 0.0
            )

            prior_hist_tools = [
                tc
                for tc, tc_called, tc_avail in tools_by_agent.get(ex.agent_id, [])
                if tc.execution_id != ex.execution_id
                and tc_called >= window_start
                and tc_avail is not None
                and tc_avail < started_utc
            ]
            hist_tool_success_rate = (
                sum(1 for tc in prior_hist_tools if tc.success) / len(prior_hist_tools)
                if prior_hist_tools
                else 1.0
            )
            hist_latencies = [float(tc.latency_ms) for tc in prior_hist_tools if tc.latency_ms is not None]
            hist_tool_avg_latency_ms = float(np.mean(hist_latencies)) if hist_latencies else 0.0

            # Determine checkpoint step numbers: early_step_2 and mid_50pct (deduped if equal)
            mid_step_num = max(3, math.floor(0.5 * expected_steps))
            policy_targets: list[tuple[str, int]] = [("early_step_2", 2)]
            if mid_step_num != 2:
                policy_targets.append(("mid_50pct", mid_step_num))

            step_by_num = {st.step_number: (st, st_start, st_end) for st, st_start, st_end in exec_steps}
            emitted_for_exec = 0

            for policy_name, target_step_num in policy_targets:
                if target_step_num not in step_by_num:
                    excluded.append(
                        CheckpointExcludedRecord(
                            ex.execution_id,
                            ex.status,
                            "step_not_reached_before_termination",
                            checkpoint_policy=policy_name,
                        )
                    )
                    continue

                _st, _st_start, cp_time = step_by_num[target_step_num]
                if cp_time is None:
                    excluded.append(
                        CheckpointExcludedRecord(
                            ex.execution_id,
                            ex.status,
                            "missing_step_latency_for_checkpoint_time",
                            checkpoint_policy=policy_name,
                        )
                    )
                    continue

                if completed_utc <= cp_time + horizon_delta:
                    excluded.append(
                        CheckpointExcludedRecord(
                            ex.execution_id,
                            ex.status,
                            "terminated_before_or_within_min_horizon",
                            checkpoint_policy=policy_name,
                        )
                    )
                    continue

                # Valid checkpoint at cp_time (T)
                emitted_for_exec += 1
                eligible_exec_ids_with_checkpoints.add(ex.execution_id)
                if ex.status in FAILURE_STATUSES:
                    eligible_failure_exec_ids.add(ex.execution_id)

                completed_steps = [
                    (st, st_start, st_end)
                    for st, st_start, st_end in exec_steps
                    if st.step_number <= target_step_num and st_end is not None and st_end <= cp_time
                ]
                completed_steps_count = len(completed_steps)
                step_lats = [float(st.latency_ms) for st, _, _ in completed_steps if st.latency_ms is not None]
                avg_step_lat = float(np.mean(step_lats)) if step_lats else 0.0
                max_step_lat = float(np.max(step_lats)) if step_lats else 0.0

                elapsed_ms = max(0.0, (cp_time - started_utc).total_seconds() * 1000.0)
                lead_time_ms = (completed_utc - cp_time).total_seconds() * 1000.0

                # Tool calls of THIS execution completed <= cp_time
                completed_step_ids = {st.step_id for st, _, _ in completed_steps}
                obs_tools = [
                    tc
                    for tc, _tc_called, tc_avail in tools_by_exec.get(ex.execution_id, [])
                    if (tc_avail is not None and tc_avail <= cp_time)
                    or (tc_avail is None and tc.step_id in completed_step_ids)
                ]
                tc_count = len(obs_tools)
                tc_failures = sum(1 for tc in obs_tools if not tc.success)
                tc_timeouts = sum(
                    1 for tc in obs_tools if tc.error_message and "timeout" in tc.error_message.lower()
                )
                tc_lats = [float(tc.latency_ms) for tc in obs_tools if tc.latency_ms is not None]
                avg_tc_lat = float(np.mean(tc_lats)) if tc_lats else 0.0
                max_tc_lat = float(np.max(tc_lats)) if tc_lats else 0.0
                tc_success_rate = 1.0 - (tc_failures / tc_count) if tc_count > 0 else 1.0
                unique_tools = len({tc.tool_name for tc in obs_tools})

                # Telemetry of THIS execution with created_at <= cp_time AND (ingested_at is None or <= cp_time)
                obs_events = [
                    ev
                    for ev, ev_created, ev_ingested in events_by_exec.get(ex.execution_id, [])
                    if ev_created <= cp_time and (ev_ingested is None or ev_ingested <= cp_time)
                ]
                tool_retries = sum(1 for ev in obs_events if ev.event_type == "tool_retry")
                err_events = sum(1 for ev in obs_events if ev.severity in ("error", "critical"))
                warn_events = sum(1 for ev in obs_events if ev.severity == "warning")
                tokens_so_far = sum(
                    tok
                    for ev in obs_events
                    if ev.event_type == "token_count"
                    and (tok := _extract_valid_tokens(ev.payload)) is not None
                )
                latency_ratio = (
                    avg_tc_lat / max(hist_tool_avg_latency_ms, 1.0)
                    if tc_count > 0 and hist_tool_avg_latency_ms > 0
                    else 1.0
                )

                # Concurrency and 1h recent failure rate at cp_time
                concurrent_at_t = sum(
                    1
                    for o_ex, o_start, o_end in all_execs_norm
                    if o_ex.execution_id != ex.execution_id
                    and o_start <= cp_time
                    and (o_end is None or o_end > cp_time)
                )
                one_h_ago = cp_time - one_hour
                recent_comp = [
                    o_ex
                    for o_ex, _, o_end in all_execs_norm
                    if o_ex.execution_id != ex.execution_id
                    and o_end is not None
                    and one_h_ago <= o_end < cp_time
                    and o_ex.status in ELIGIBLE_STATUSES
                ]
                recent_fail_1h = (
                    sum(1 for o_ex in recent_comp if o_ex.status in FAILURE_STATUSES) / len(recent_comp)
                    if recent_comp
                    else 0.0
                )

                cp_id = deterministic_checkpoint_id(ex.execution_id, policy_name, target_step_num)
                target_label = 1 if ex.status in FAILURE_STATUSES else 0

                rows.append(
                    {
                        "checkpoint_id": cp_id,
                        "execution_id": ex.execution_id,
                        "agent_id": ex.agent_id,
                        "checkpoint_policy": policy_name,
                        "checkpoint_step": target_step_num,
                        "checkpoint_time": cp_time.isoformat(),
                        "execution_started_at": started_utc.isoformat(),
                        "completed_at": completed_utc.isoformat(),
                        "status": ex.status,
                        "lead_time_ms": round(lead_time_ms, 2),
                        "archetype": archetype,
                        "scenario": ex.scenario,
                        # 24 Features
                        "agent_type_code": agent_type_code,
                        "concurrent_executions_at_t": concurrent_at_t,
                        "completed_steps_so_far": completed_steps_count,
                        "expected_steps": expected_steps,
                        "remaining_expected_steps": max(0, expected_steps - completed_steps_count),
                        "progress_ratio": round(completed_steps_count / max(expected_steps, 1), 6),
                        "elapsed_execution_ms": round(elapsed_ms, 2),
                        "avg_step_latency_so_far_ms": round(avg_step_lat, 2),
                        "max_step_latency_so_far_ms": round(max_step_lat, 2),
                        "tool_call_count_so_far": tc_count,
                        "tool_failure_count_so_far": tc_failures,
                        "tool_timeout_count_so_far": tc_timeouts,
                        "tool_retry_count_so_far": tool_retries,
                        "tool_success_rate_so_far": round(tc_success_rate, 6),
                        "avg_tool_latency_so_far_ms": round(avg_tc_lat, 2),
                        "max_tool_latency_so_far_ms": round(max_tc_lat, 2),
                        "unique_tools_used_so_far": unique_tools,
                        "error_events_so_far": err_events,
                        "warning_events_so_far": warn_events,
                        "tokens_consumed_so_far": tokens_so_far,
                        "latency_ratio_vs_hist_baseline": round(latency_ratio, 6),
                        "hist_agent_failure_rate": round(hist_agent_failure_rate, 6),
                        "hist_tool_success_rate": round(hist_tool_success_rate, 6),
                        "recent_failure_rate_1h": round(recent_fail_1h, 6),
                        TARGET_COLUMN: target_label,
                    }
                )

        ordered_cols = list(CHECKPOINT_METADATA_COLUMNS) + list(CHECKPOINT_FEATURE_COLUMNS) + [TARGET_COLUMN]
        df = pd.DataFrame(rows, columns=ordered_cols) if rows else pd.DataFrame(columns=ordered_cols)
        df = self._enforce_dtypes_and_impute(df)

        coverage_pct = (
            round((len(eligible_failure_exec_ids) / source_failure_execs) * 100.0, 2)
            if source_failure_execs > 0
            else 0.0
        )
        stats = {
            "total_source_executions": len(seen_exec_ids),
            "eligible_terminal_executions": len(eligible_execs),
            "executions_with_checkpoints": len(eligible_exec_ids_with_checkpoints),
            "source_failure_executions": source_failure_execs,
            "eligible_failure_executions_with_checkpoints": len(eligible_failure_exec_ids),
            "early_failure_coverage_pct": coverage_pct,
            "ingestion_time_available": has_any_ingested_at,
            "ingestion_time_limitation": (
                "telemetry_events table lacks an ingested_at column; historical DB extraction "
                "filters by created_at <= T (and enforces ingested_at <= T when provided)."
            ),
        }
        return df, excluded, stats

    @staticmethod
    def _enforce_dtypes_and_impute(df: pd.DataFrame) -> pd.DataFrame:
        for spec in CHECKPOINT_FEATURE_SPECS:
            if spec.name not in df.columns:
                continue
            series = pd.to_numeric(df[spec.name], errors="coerce")
            series = series.replace([np.inf, -np.inf], np.nan).fillna(spec.default_if_missing)
            df[spec.name] = series.astype(spec.dtype)
        if TARGET_COLUMN in df.columns:
            df[TARGET_COLUMN] = pd.to_numeric(df[TARGET_COLUMN], errors="coerce").fillna(0).astype("int64")
        return df


def extract_live_checkpoint_features(
    execution: CheckpointExecutionRecord,
    agent: AgentRecord | None,
    steps: list[CheckpointStepRecord],
    tool_calls: list[CheckpointToolCallRecord],
    telemetry_events: list[CheckpointTelemetryRecord],
    prior_agent_executions: list[CheckpointExecutionRecord],
    prior_agent_tool_calls: list[CheckpointToolCallRecord],
    concurrent_executions_at_t: int,
    checkpoint_policy: str,
    lookback_days: int = 30,
) -> tuple[dict[str, float | int], datetime, int] | None:
    """Extract point-in-time-safe checkpoint features for a single live/shadow checkpoint.

    Never reads ``execution.status`` or ``execution.completed_at`` as model features.
    Returns ``(features_dict, checkpoint_time, checkpoint_step)`` or ``None`` if the
    target checkpoint step has not completed or has missing latency.
    """
    if execution.started_at is None:
        return None
    if execution.status in ("cancelled", "pending"):
        return None

    started_utc = _ensure_utc(execution.started_at)
    archetype = agent.type if agent is not None else "unknown"
    agent_type_code = AGENT_TYPE_ENCODING.get(archetype, -1)
    config = agent.config if agent is not None and isinstance(agent.config, dict) else {}
    raw_expected = config.get("expected_steps")
    expected_steps = (
        int(raw_expected)
        if isinstance(raw_expected, int) and raw_expected >= 1
        else ARCHETYPE_DEFAULT_EXPECTED_STEPS.get(archetype, 6)
    )

    if checkpoint_policy == "early_step_2":
        target_step_num = 2
    elif checkpoint_policy == "mid_50pct":
        target_step_num = max(3, math.floor(0.5 * expected_steps))
        if target_step_num == 2:
            return None
    else:
        return None

    step_entries: list[tuple[CheckpointStepRecord, datetime, datetime | None]] = []
    for st in steps:
        st_start = _ensure_utc(st.started_at)
        st_end = (
            st_start + timedelta(milliseconds=st.latency_ms)
            if st.latency_ms is not None
            else None
        )
        step_entries.append((st, st_start, st_end))
    step_entries.sort(key=lambda item: item[0].step_number)

    step_by_num = {st.step_number: (st, st_start, st_end) for st, st_start, st_end in step_entries}
    if target_step_num not in step_by_num:
        return None

    _st, _st_start, cp_time = step_by_num[target_step_num]
    if cp_time is None:
        return None

    # Pre-start historical context strictly before execution.started_at
    window_start = started_utc - timedelta(days=lookback_days)
    prior_execs = [
        p
        for p in prior_agent_executions
        if p.execution_id != execution.execution_id
        and p.completed_at is not None
        and p.started_at is not None
        and _ensure_utc(p.completed_at) < started_utc
        and _ensure_utc(p.started_at) >= window_start
    ]
    hist_agent_failure_rate = (
        sum(1 for p in prior_execs if p.status in FAILURE_STATUSES) / len(prior_execs)
        if prior_execs
        else 0.0
    )

    prior_tools = [
        tc
        for tc in prior_agent_tool_calls
        if tc.execution_id != execution.execution_id
        and _ensure_utc(tc.called_at) >= window_start
        and tc.latency_ms is not None
        and _ensure_utc(tc.called_at) + timedelta(milliseconds=tc.latency_ms) < started_utc
    ]
    hist_tool_success_rate = (
        sum(1 for tc in prior_tools if tc.success) / len(prior_tools) if prior_tools else 1.0
    )
    hist_lats = [float(tc.latency_ms) for tc in prior_tools if tc.latency_ms is not None]
    hist_tool_avg_latency_ms = float(np.mean(hist_lats)) if hist_lats else 0.0

    completed_steps = [
        (st, st_start, st_end)
        for st, st_start, st_end in step_entries
        if st.step_number <= target_step_num and st_end is not None and st_end <= cp_time
    ]
    completed_steps_count = len(completed_steps)
    step_lats = [float(st.latency_ms) for st, _, _ in completed_steps if st.latency_ms is not None]
    avg_step_lat = float(np.mean(step_lats)) if step_lats else 0.0
    max_step_lat = float(np.max(step_lats)) if step_lats else 0.0
    elapsed_ms = max(0.0, (cp_time - started_utc).total_seconds() * 1000.0)

    step_end_map = {st.step_id: st_end for st, _, st_end in step_entries}
    completed_step_ids = {st.step_id for st, _, _ in completed_steps}
    obs_tools: list[CheckpointToolCallRecord] = []
    for tc in tool_calls:
        called_utc = _ensure_utc(tc.called_at)
        if tc.latency_ms is not None:
            avail_utc: datetime | None = called_utc + timedelta(milliseconds=tc.latency_ms)
        elif tc.step_id is not None and tc.step_id in step_end_map:
            avail_utc = step_end_map[tc.step_id]
        else:
            avail_utc = None
        if (avail_utc is not None and avail_utc <= cp_time) or (
            avail_utc is None and tc.step_id in completed_step_ids
        ):
            obs_tools.append(tc)

    tc_count = len(obs_tools)
    tc_failures = sum(1 for tc in obs_tools if not tc.success)
    tc_timeouts = sum(
        1 for tc in obs_tools if tc.error_message and "timeout" in tc.error_message.lower()
    )
    tc_lats = [float(tc.latency_ms) for tc in obs_tools if tc.latency_ms is not None]
    avg_tc_lat = float(np.mean(tc_lats)) if tc_lats else 0.0
    max_tc_lat = float(np.max(tc_lats)) if tc_lats else 0.0
    tc_success_rate = 1.0 - (tc_failures / tc_count) if tc_count > 0 else 1.0
    unique_tools = len({tc.tool_name for tc in obs_tools})

    obs_events = [
        ev
        for ev in telemetry_events
        if _ensure_utc(ev.created_at) <= cp_time
        and (ev.ingested_at is None or _ensure_utc(ev.ingested_at) <= cp_time)
    ]
    tool_retries = sum(1 for ev in obs_events if ev.event_type == "tool_retry")
    err_events = sum(1 for ev in obs_events if ev.severity in ("error", "critical"))
    warn_events = sum(1 for ev in obs_events if ev.severity == "warning")
    tokens_so_far = sum(
        tok
        for ev in obs_events
        if ev.event_type == "token_count"
        and (tok := _extract_valid_tokens(ev.payload)) is not None
    )
    latency_ratio = (
        avg_tc_lat / max(hist_tool_avg_latency_ms, 1.0)
        if tc_count > 0 and hist_tool_avg_latency_ms > 0
        else 1.0
    )

    features: dict[str, float | int] = {
        "agent_type_code": int(agent_type_code),
        "concurrent_executions_at_t": int(max(0, concurrent_executions_at_t)),
        "completed_steps_so_far": int(completed_steps_count),
        "expected_steps": int(expected_steps),
        "remaining_expected_steps": int(max(0, expected_steps - completed_steps_count)),
        "progress_ratio": round(completed_steps_count / max(expected_steps, 1), 6),
        "elapsed_execution_ms": round(elapsed_ms, 3),
        "avg_step_latency_so_far_ms": round(avg_step_lat, 3),
        "max_step_latency_so_far_ms": round(max_step_lat, 3),
        "tool_call_count_so_far": int(tc_count),
        "tool_failure_count_so_far": int(tc_failures),
        "tool_timeout_count_so_far": int(tc_timeouts),
        "tool_retry_count_so_far": int(tool_retries),
        "tool_success_rate_so_far": round(tc_success_rate, 6),
        "avg_tool_latency_so_far_ms": round(avg_tc_lat, 3),
        "max_tool_latency_so_far_ms": round(max_tc_lat, 3),
        "unique_tools_used_so_far": int(unique_tools),
        "error_events_so_far": int(err_events),
        "warning_events_so_far": int(warn_events),
        "tokens_consumed_so_far": int(tokens_so_far),
        "latency_ratio_vs_hist_baseline": round(latency_ratio, 6),
        "hist_agent_failure_rate": round(hist_agent_failure_rate, 6),
        "hist_tool_success_rate": round(hist_tool_success_rate, 6),
        "recent_failure_rate_1h": 0.0,  # Excluded in Variant B; kept 0.0 for schema completeness
    }
    return features, cp_time, target_step_num


