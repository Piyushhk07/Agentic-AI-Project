"""Point-in-Time Feature Engineering Pipeline.

Transforms normalized execution, agent, tool-call, and telemetry records into
a leakage-free tabular Pandas DataFrame ready for XGBoost and Isolation Forest.

Design principles:
- Strictly DB-independent (operates on in-memory dataclasses).
- Point-in-time invariant: every feature for execution E at prediction_time
  T = E.started_at uses ONLY data with timestamp < T (or <= T for active
  concurrency at launch).
- Deterministic, CPU-first, and memory-efficient.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np
import pandas as pd

from app.ml.dataset_contract import (
    AGENT_TYPE_ENCODING,
    ELIGIBLE_STATUSES,
    EXCLUDED_STATUSES,
    FAILURE_STATUSES,
    FEATURE_COLUMNS,
    FEATURE_SPECS,
    METADATA_COLUMNS,
    PROHIBITED_LEAKAGE_COLUMNS,
    TARGET_COLUMN,
)

# ---------------------------------------------------------------------------
# Normalized Input Records (DB-agnostic)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AgentRecord:
    """Normalized agent metadata."""

    agent_id: str
    type: str
    config: dict[str, Any]
    created_at: datetime


@dataclass(frozen=True)
class ExecutionRecord:
    """Normalized execution record."""

    execution_id: str
    agent_id: str
    task_id: str
    status: str
    started_at: datetime | None
    completed_at: datetime | None


@dataclass(frozen=True)
class ToolCallRecord:
    """Normalized tool call record."""

    execution_id: str
    agent_id: str
    tool_name: str
    latency_ms: int | None
    success: bool
    error_message: str | None
    called_at: datetime


@dataclass(frozen=True)
class TelemetryEventRecord:
    """Normalized telemetry event record."""

    execution_id: str
    agent_id: str
    event_type: str
    severity: str
    payload: dict[str, Any]
    created_at: datetime


@dataclass(frozen=True)
class ExcludedRecord:
    """Audit record for an execution excluded from the supervised dataset."""

    execution_id: str
    status: str
    reason: str


# ---------------------------------------------------------------------------
# Leakage Guard
# ---------------------------------------------------------------------------


def assert_no_leakage(feature_columns: list[str] | tuple[str, ...]) -> None:
    """Verify that no prohibited post-outcome column appears in feature_columns.

    Args:
        feature_columns: Column names intended as model inputs.

    Raises:
        ValueError: If any prohibited leakage column is present.
    """
    leaking = sorted(set(feature_columns) & PROHIBITED_LEAKAGE_COLUMNS)
    if leaking:
        raise ValueError(f"Data leakage detected: prohibited columns in features: {leaking}")


def _ensure_utc(dt: datetime) -> datetime:
    """Normalize a datetime to timezone-aware UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _extract_valid_tokens(payload: dict[str, Any]) -> int | None:
    """Extract a valid non-negative integer total_tokens from a telemetry payload."""
    val = payload.get("total_tokens")
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, int) and val >= 0:
        return val
    if isinstance(val, str) and val.isdigit():
        return int(val)
    return None


# ---------------------------------------------------------------------------
# Feature Builder
# ---------------------------------------------------------------------------


class PointInTimeFeatureBuilder:
    """Builds leakage-free execution-start feature vectors using Pandas and NumPy."""

    def __init__(self, lookback_days: int = 30) -> None:
        """Initialize the feature builder.

        Args:
            lookback_days: Historical lookback window in days for agent/tool/telemetry
                aggregates prior to prediction_time.
        """
        if lookback_days < 1:
            raise ValueError("lookback_days must be >= 1")
        self.lookback_days = lookback_days

    def build_dataset(
        self,
        agents: list[AgentRecord],
        executions: list[ExecutionRecord],
        tool_calls: list[ToolCallRecord],
        telemetry_events: list[TelemetryEventRecord],
    ) -> tuple[pd.DataFrame, list[ExcludedRecord]]:
        """Build the complete point-in-time feature + target DataFrame.

        Args:
            agents: Registered agent records.
            executions: Execution records (eligible + ineligible).
            tool_calls: Historical tool call records.
            telemetry_events: Historical telemetry event records.

        Returns:
            Tuple of (DataFrame sorted chronologically by prediction_time,
            list of ExcludedRecord with explicit exclusion reasons).
        """
        assert_no_leakage(FEATURE_COLUMNS)

        agent_map: dict[str, AgentRecord] = {a.agent_id: a for a in agents}
        lookback_delta = timedelta(days=self.lookback_days)
        one_hour = timedelta(hours=1)

        # Index all normalized executions for concurrency and historical lookups
        all_execs_norm: list[tuple[ExecutionRecord, datetime, datetime | None]] = []
        execs_by_agent: dict[str, list[tuple[ExecutionRecord, datetime, datetime]]] = {}
        seen_exec_ids: set[str] = set()
        eligible_execs: list[tuple[ExecutionRecord, datetime, datetime]] = []
        excluded: list[ExcludedRecord] = []

        for ex in executions:
            if ex.execution_id in seen_exec_ids:
                excluded.append(
                    ExcludedRecord(
                        execution_id=ex.execution_id,
                        status=ex.status,
                        reason="duplicate_execution_id",
                    )
                )
                continue
            seen_exec_ids.add(ex.execution_id)

            if ex.started_at is None:
                excluded.append(
                    ExcludedRecord(
                        execution_id=ex.execution_id,
                        status=ex.status,
                        reason="missing_started_at",
                    )
                )
                continue

            started_utc = _ensure_utc(ex.started_at)
            completed_utc = _ensure_utc(ex.completed_at) if ex.completed_at is not None else None
            all_execs_norm.append((ex, started_utc, completed_utc))

            if ex.status in EXCLUDED_STATUSES or ex.status not in ELIGIBLE_STATUSES:
                excluded.append(
                    ExcludedRecord(
                        execution_id=ex.execution_id,
                        status=ex.status,
                        reason=f"excluded_status:{ex.status}",
                    )
                )
                continue

            if completed_utc is None:
                excluded.append(
                    ExcludedRecord(
                        execution_id=ex.execution_id,
                        status=ex.status,
                        reason="missing_completed_at",
                    )
                )
                continue

            if completed_utc < started_utc:
                excluded.append(
                    ExcludedRecord(
                        execution_id=ex.execution_id,
                        status=ex.status,
                        reason="invalid_timestamp_order",
                    )
                )
                continue

            eligible_execs.append((ex, started_utc, completed_utc))
            execs_by_agent.setdefault(ex.agent_id, []).append((ex, started_utc, completed_utc))

        # Map execution_id -> completed_at (UTC) for fallback tool completion time
        exec_completed_map: dict[str, datetime | None] = {
            ex.execution_id: completed_utc for ex, _, completed_utc in all_execs_norm
        }

        # Index tool calls and telemetry events by agent_id with outcome-availability timestamp
        tools_by_agent: dict[str, list[tuple[ToolCallRecord, datetime, datetime | None]]] = {}
        for tc in tool_calls:
            called_utc = _ensure_utc(tc.called_at)
            if tc.latency_ms is not None:
                available_utc: datetime | None = called_utc + timedelta(milliseconds=tc.latency_ms)
            else:
                available_utc = exec_completed_map.get(tc.execution_id)
            tools_by_agent.setdefault(tc.agent_id, []).append((tc, called_utc, available_utc))

        events_by_agent: dict[str, list[tuple[TelemetryEventRecord, datetime]]] = {}
        for ev in telemetry_events:
            events_by_agent.setdefault(ev.agent_id, []).append((ev, _ensure_utc(ev.created_at)))

        # Sort eligible executions chronologically by prediction_time (started_at)
        eligible_execs.sort(key=lambda item: (item[1], item[0].execution_id))

        rows: list[dict[str, Any]] = []
        for ex, pred_time, completed_utc in eligible_execs:
            window_start = pred_time - lookback_delta
            agent = agent_map.get(ex.agent_id)

            # --- A. Execution Context Features ---
            agent_type_code = (
                AGENT_TYPE_ENCODING.get(agent.type, -1) if agent is not None else -1
            )
            config = agent.config if agent is not None and isinstance(agent.config, dict) else {}
            config_key_count = len(config)
            config_has_expected_steps = 1 if "expected_steps" in config else 0

            if agent is not None:
                agent_created_utc = _ensure_utc(agent.created_at)
                agent_age_hours = max(0.0, (pred_time - agent_created_utc).total_seconds() / 3600.0)
            else:
                agent_age_hours = 0.0

            concurrent_at_start = sum(
                1
                for other_ex, other_start, other_end in all_execs_norm
                if other_ex.execution_id != ex.execution_id
                and other_start <= pred_time
                and (other_end is None or other_end > pred_time)
            )

            # --- B. Historical Performance Features (completed_at < pred_time) ---
            prior_execs = [
                (p_ex, p_start, p_end)
                for p_ex, p_start, p_end in execs_by_agent.get(ex.agent_id, [])
                if p_ex.execution_id != ex.execution_id
                and p_end < pred_time
                and p_start >= window_start
            ]
            hist_exec_count = len(prior_execs)
            if hist_exec_count > 0:
                hist_succeeded = sum(1 for p_ex, _, _ in prior_execs if p_ex.status == "succeeded")
                hist_failed = sum(
                    1 for p_ex, _, _ in prior_execs if p_ex.status in FAILURE_STATUSES
                )
                hist_timeouts = sum(1 for p_ex, _, _ in prior_execs if p_ex.status == "timeout")
                hist_success_rate = hist_succeeded / hist_exec_count
                hist_failure_rate = hist_failed / hist_exec_count
                hist_timeout_rate = hist_timeouts / hist_exec_count
                durations_ms = np.array(
                    [(p_end - p_start).total_seconds() * 1000.0 for _, p_start, p_end in prior_execs],
                    dtype=np.float64,
                )
                hist_avg_duration_ms = float(np.mean(durations_ms))
                hist_p95_duration_ms = float(np.percentile(durations_ms, 95))
            else:
                hist_success_rate = 0.0
                hist_failure_rate = 0.0
                hist_timeout_rate = 0.0
                hist_avg_duration_ms = 0.0
                hist_p95_duration_ms = 0.0

            # --- C. Historical Tool Behaviour Features (outcome available < pred_time) ---
            prior_tools = [
                tc
                for tc, tc_time, tc_avail in tools_by_agent.get(ex.agent_id, [])
                if tc.execution_id != ex.execution_id
                and tc_time >= window_start
                and tc_avail is not None
                and tc_avail < pred_time
            ]
            hist_tool_call_count = len(prior_tools)
            if hist_tool_call_count > 0:
                tool_successes = sum(1 for tc in prior_tools if tc.success)
                hist_tool_success_rate = tool_successes / hist_tool_call_count
                latencies = [
                    float(tc.latency_ms) for tc in prior_tools if tc.latency_ms is not None
                ]
                hist_tool_avg_latency_ms = float(np.mean(latencies)) if latencies else 0.0
                tool_timeouts = sum(
                    1
                    for tc in prior_tools
                    if tc.error_message and "timeout" in tc.error_message.lower()
                )
                hist_tool_timeout_rate = tool_timeouts / hist_tool_call_count
                hist_unique_tools_count = len({tc.tool_name for tc in prior_tools})
            else:
                hist_tool_success_rate = 0.0
                hist_tool_avg_latency_ms = 0.0
                hist_tool_timeout_rate = 0.0
                hist_unique_tools_count = 0

            # --- D. Historical Telemetry-Derived Features (created_at < pred_time) ---
            prior_events = [
                ev
                for ev, ev_time in events_by_agent.get(ex.agent_id, [])
                if ev.execution_id != ex.execution_id
                and window_start <= ev_time < pred_time
            ]
            hist_telemetry_event_count = len(prior_events)
            if hist_telemetry_event_count > 0:
                error_events = sum(
                    1 for ev in prior_events if ev.severity in ("error", "critical")
                )
                warning_events = sum(1 for ev in prior_events if ev.severity == "warning")
                hist_error_event_rate = error_events / hist_telemetry_event_count
                hist_warning_event_rate = warning_events / hist_telemetry_event_count
                hist_rate_limit_count = sum(
                    1 for ev in prior_events if ev.event_type == "rate_limit_hit"
                )
                token_vals = [
                    tok
                    for ev in prior_events
                    if ev.event_type == "token_count"
                    and (tok := _extract_valid_tokens(ev.payload)) is not None
                ]
                hist_avg_tokens_per_event = float(np.mean(token_vals)) if token_vals else 0.0
            else:
                hist_error_event_rate = 0.0
                hist_warning_event_rate = 0.0
                hist_rate_limit_count = 0
                hist_avg_tokens_per_event = 0.0

            # --- E. Temporal & Workload Features (UTC) ---
            hour_of_day_utc = pred_time.hour
            day_of_week_utc = pred_time.weekday()
            one_hour_ago = pred_time - one_hour

            recent_exec_count_1h = sum(
                1
                for other_ex, other_start, _ in all_execs_norm
                if other_ex.execution_id != ex.execution_id
                and one_hour_ago <= other_start < pred_time
            )
            recent_completed_1h = [
                other_ex
                for other_ex, _, other_end in all_execs_norm
                if other_ex.execution_id != ex.execution_id
                and other_end is not None
                and one_hour_ago <= other_end < pred_time
                and other_ex.status in ELIGIBLE_STATUSES
            ]
            if recent_completed_1h:
                recent_failures_1h = sum(
                    1 for other_ex in recent_completed_1h if other_ex.status in FAILURE_STATUSES
                )
                recent_failure_rate_1h = recent_failures_1h / len(recent_completed_1h)
            else:
                recent_failure_rate_1h = 0.0

            duration_ms = round((completed_utc - pred_time).total_seconds() * 1000.0, 2)
            target_label = 1 if ex.status in FAILURE_STATUSES else 0

            rows.append(
                {
                    # Metadata
                    "execution_id": ex.execution_id,
                    "agent_id": ex.agent_id,
                    "task_id": ex.task_id,
                    "prediction_time": pred_time.isoformat(),
                    "status": ex.status,
                    "completed_at": completed_utc.isoformat(),
                    "duration_ms": duration_ms,
                    # Features
                    "agent_type_code": agent_type_code,
                    "config_key_count": config_key_count,
                    "config_has_expected_steps": config_has_expected_steps,
                    "concurrent_executions_at_start": concurrent_at_start,
                    "agent_age_hours": round(agent_age_hours, 4),
                    "hist_exec_count": hist_exec_count,
                    "hist_success_rate": round(hist_success_rate, 6),
                    "hist_failure_rate": round(hist_failure_rate, 6),
                    "hist_timeout_rate": round(hist_timeout_rate, 6),
                    "hist_avg_duration_ms": round(hist_avg_duration_ms, 2),
                    "hist_p95_duration_ms": round(hist_p95_duration_ms, 2),
                    "hist_tool_call_count": hist_tool_call_count,
                    "hist_tool_success_rate": round(hist_tool_success_rate, 6),
                    "hist_tool_avg_latency_ms": round(hist_tool_avg_latency_ms, 2),
                    "hist_tool_timeout_rate": round(hist_tool_timeout_rate, 6),
                    "hist_unique_tools_count": hist_unique_tools_count,
                    "hist_telemetry_event_count": hist_telemetry_event_count,
                    "hist_error_event_rate": round(hist_error_event_rate, 6),
                    "hist_warning_event_rate": round(hist_warning_event_rate, 6),
                    "hist_rate_limit_count": hist_rate_limit_count,
                    "hist_avg_tokens_per_event": round(hist_avg_tokens_per_event, 2),
                    "hour_of_day_utc": hour_of_day_utc,
                    "day_of_week_utc": day_of_week_utc,
                    "recent_exec_count_1h": recent_exec_count_1h,
                    "recent_failure_rate_1h": round(recent_failure_rate_1h, 6),
                    # Target
                    TARGET_COLUMN: target_label,
                }
            )

        ordered_columns = list(METADATA_COLUMNS) + list(FEATURE_COLUMNS) + [TARGET_COLUMN]
        if not rows:
            df = pd.DataFrame(columns=ordered_columns)
        else:
            df = pd.DataFrame(rows, columns=ordered_columns)

        df = self._enforce_dtypes_and_impute(df)
        return df, excluded

    @staticmethod
    def _enforce_dtypes_and_impute(df: pd.DataFrame) -> pd.DataFrame:
        """Apply deterministic missing-value imputation and strict numeric dtypes."""
        for spec in FEATURE_SPECS:
            if spec.name not in df.columns:
                continue
            series = pd.to_numeric(df[spec.name], errors="coerce")
            series = series.replace([np.inf, -np.inf], np.nan).fillna(spec.default_if_missing)
            df[spec.name] = series.astype(spec.dtype)

        if TARGET_COLUMN in df.columns:
            df[TARGET_COLUMN] = pd.to_numeric(df[TARGET_COLUMN], errors="coerce").fillna(0).astype("int64")
        return df

