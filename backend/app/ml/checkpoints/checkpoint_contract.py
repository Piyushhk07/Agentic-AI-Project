"""In-Flight Checkpoint ML Dataset Contract (checkpoint_v1).

Defines the 24-feature checkpoint contract, checkpoint policies, target
eligibility rules, and prohibited leakage columns. Separate from the
25-feature start-time `dataset_contract.py` (which remains untouched).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

CHECKPOINT_DATASET_VERSION = "1.0.0"
CHECKPOINT_FEATURE_SCHEMA_VERSION = "1.0.0"
MIN_HORIZON_MS = 100

CheckpointPolicyType = Literal["early_step_2", "mid_50pct"]
CHECKPOINT_POLICIES: tuple[CheckpointPolicyType, ...] = ("early_step_2", "mid_50pct")

TARGET_COLUMN = "target_will_fail"

FAILURE_STATUSES: frozenset[str] = frozenset({"failed", "timeout"})
SUCCESS_STATUSES: frozenset[str] = frozenset({"succeeded"})
ELIGIBLE_STATUSES: frozenset[str] = FAILURE_STATUSES | SUCCESS_STATUSES
EXCLUDED_STATUSES: frozenset[str] = frozenset({"cancelled", "pending", "running"})

AGENT_TYPE_ENCODING: dict[str, int] = {
    "langgraph": 0,
    "react": 1,
    "custom": 2,
    "openai_functions": 3,
    "crewai": 4,
}

ARCHETYPE_DEFAULT_EXPECTED_STEPS: dict[str, int] = {
    "react": 6,
    "langgraph": 7,
    "openai_functions": 4,
    "crewai": 9,
    "custom": 4,
}

CHECKPOINT_METADATA_COLUMNS: tuple[str, ...] = (
    "checkpoint_id",
    "execution_id",
    "agent_id",
    "checkpoint_policy",
    "checkpoint_step",
    "checkpoint_time",
    "execution_started_at",
    "completed_at",
    "status",
    "lead_time_ms",
    "archetype",
    "scenario",
)

CHECKPOINT_PROHIBITED_LEAKAGE_COLUMNS: frozenset[str] = frozenset(
    {
        "checkpoint_id",
        "execution_id",
        "agent_id",
        "checkpoint_policy",
        "checkpoint_step",
        "checkpoint_time",
        "execution_started_at",
        "completed_at",
        "status",
        "lead_time_ms",
        "duration_ms",
        "error_message",
        "outcome",
        "archetype",
        "scenario",
        "dataset_run_id",
        "target_will_fail",
        # Explicitly excluded temporal proxies / constant config features:
        "agent_age_hours",
        "hist_exec_count",
        "config_key_count",
        "config_has_expected_steps",
    }
)


@dataclass(frozen=True)
class CheckpointFeatureSpec:
    """Metadata specification for a single checkpoint ML feature."""

    name: str
    dtype: Literal["int64", "float64"]
    category: Literal["context", "progress", "tool", "telemetry", "history"]
    source_table: str
    availability_rule: str
    min_value: float | None = 0.0
    max_value: float | None = None
    default_if_missing: float = 0.0


CHECKPOINT_FEATURE_SPECS: tuple[CheckpointFeatureSpec, ...] = (
    # Context (2)
    CheckpointFeatureSpec(
        name="agent_type_code",
        dtype="int64",
        category="context",
        source_table="agents.type",
        availability_rule="Known at agent registration before execution.started_at",
        min_value=-1.0,
        max_value=10.0,
        default_if_missing=-1.0,
    ),
    CheckpointFeatureSpec(
        name="concurrent_executions_at_t",
        dtype="int64",
        category="context",
        source_table="executions",
        availability_rule="Other executions with started_at <= T and (completed_at IS NULL or > T)",
        default_if_missing=0.0,
    ),
    # Progress (7)
    CheckpointFeatureSpec(
        name="completed_steps_so_far",
        dtype="int64",
        category="progress",
        source_table="execution_steps.step_number",
        availability_rule="Completed steps of this execution with step_end <= T",
        default_if_missing=0.0,
    ),
    CheckpointFeatureSpec(
        name="expected_steps",
        dtype="int64",
        category="progress",
        source_table="agents.config",
        availability_rule="Configured expected_steps or archetype default at started_at",
        min_value=1.0,
        default_if_missing=6.0,
    ),
    CheckpointFeatureSpec(
        name="remaining_expected_steps",
        dtype="int64",
        category="progress",
        source_table="execution_steps, agents.config",
        availability_rule="max(0, expected_steps - completed_steps_so_far) at T",
        default_if_missing=0.0,
    ),
    CheckpointFeatureSpec(
        name="progress_ratio",
        dtype="float64",
        category="progress",
        source_table="execution_steps, agents.config",
        availability_rule="completed_steps_so_far / max(expected_steps, 1) at T",
        default_if_missing=0.0,
    ),
    CheckpointFeatureSpec(
        name="elapsed_execution_ms",
        dtype="float64",
        category="progress",
        source_table="executions.started_at, execution_steps",
        availability_rule="(T - execution.started_at) * 1000 at T",
        default_if_missing=0.0,
    ),
    CheckpointFeatureSpec(
        name="avg_step_latency_so_far_ms",
        dtype="float64",
        category="progress",
        source_table="execution_steps.latency_ms",
        availability_rule="Mean latency_ms across completed steps <= T",
        default_if_missing=0.0,
    ),
    CheckpointFeatureSpec(
        name="max_step_latency_so_far_ms",
        dtype="float64",
        category="progress",
        source_table="execution_steps.latency_ms",
        availability_rule="Max latency_ms across completed steps <= T",
        default_if_missing=0.0,
    ),
    # Tool Behaviour So Far (8)
    CheckpointFeatureSpec(
        name="tool_call_count_so_far",
        dtype="int64",
        category="tool",
        source_table="tool_calls",
        availability_rule="Tool calls of this execution completed at or before T",
        default_if_missing=0.0,
    ),
    CheckpointFeatureSpec(
        name="tool_failure_count_so_far",
        dtype="int64",
        category="tool",
        source_table="tool_calls.success",
        availability_rule="Tool calls of this execution with success=False completed <= T",
        default_if_missing=0.0,
    ),
    CheckpointFeatureSpec(
        name="tool_timeout_count_so_far",
        dtype="int64",
        category="tool",
        source_table="tool_calls.error_message",
        availability_rule="Tool calls of this execution with 'timeout' error completed <= T",
        default_if_missing=0.0,
    ),
    CheckpointFeatureSpec(
        name="tool_retry_count_so_far",
        dtype="int64",
        category="tool",
        source_table="telemetry_events",
        availability_rule="tool_retry events of this execution available <= T",
        default_if_missing=0.0,
    ),
    CheckpointFeatureSpec(
        name="tool_success_rate_so_far",
        dtype="float64",
        category="tool",
        source_table="tool_calls.success",
        availability_rule="1 - (tool_failure_count_so_far / tool_call_count_so_far) (1.0 if 0 calls)",
        min_value=0.0,
        max_value=1.0,
        default_if_missing=1.0,
    ),
    CheckpointFeatureSpec(
        name="avg_tool_latency_so_far_ms",
        dtype="float64",
        category="tool",
        source_table="tool_calls.latency_ms",
        availability_rule="Mean non-NULL latency_ms of tool calls completed <= T",
        default_if_missing=0.0,
    ),
    CheckpointFeatureSpec(
        name="max_tool_latency_so_far_ms",
        dtype="float64",
        category="tool",
        source_table="tool_calls.latency_ms",
        availability_rule="Max non-NULL latency_ms of tool calls completed <= T",
        default_if_missing=0.0,
    ),
    CheckpointFeatureSpec(
        name="unique_tools_used_so_far",
        dtype="int64",
        category="tool",
        source_table="tool_calls.tool_name",
        availability_rule="Distinct tool_name count across tool calls completed <= T",
        default_if_missing=0.0,
    ),
    # Telemetry So Far (4)
    CheckpointFeatureSpec(
        name="error_events_so_far",
        dtype="int64",
        category="telemetry",
        source_table="telemetry_events.severity",
        availability_rule="Events of this execution with severity in ('error','critical') available <= T",
        default_if_missing=0.0,
    ),
    CheckpointFeatureSpec(
        name="warning_events_so_far",
        dtype="int64",
        category="telemetry",
        source_table="telemetry_events.severity",
        availability_rule="Events of this execution with severity='warning' available <= T",
        default_if_missing=0.0,
    ),
    CheckpointFeatureSpec(
        name="tokens_consumed_so_far",
        dtype="int64",
        category="telemetry",
        source_table="telemetry_events.payload",
        availability_rule="Sum of valid total_tokens on token_count events available <= T",
        default_if_missing=0.0,
    ),
    CheckpointFeatureSpec(
        name="latency_ratio_vs_hist_baseline",
        dtype="float64",
        category="telemetry",
        source_table="tool_calls.latency_ms",
        availability_rule="avg_tool_latency_so_far_ms / max(hist_tool_avg_latency_ms, 1.0)",
        default_if_missing=1.0,
    ),
    # Historical Context (3)
    CheckpointFeatureSpec(
        name="hist_agent_failure_rate",
        dtype="float64",
        category="history",
        source_table="executions.status",
        availability_rule="Same-agent executions completed_at < execution.started_at within lookback",
        min_value=0.0,
        max_value=1.0,
        default_if_missing=0.0,
    ),
    CheckpointFeatureSpec(
        name="hist_tool_success_rate",
        dtype="float64",
        category="history",
        source_table="tool_calls.success",
        availability_rule="Same-agent tool calls completed < execution.started_at within lookback",
        min_value=0.0,
        max_value=1.0,
        default_if_missing=1.0,
    ),
    CheckpointFeatureSpec(
        name="recent_failure_rate_1h",
        dtype="float64",
        category="history",
        source_table="executions.(completed_at, status)",
        availability_rule="Platform-wide executions completed in [T - 1h, T)",
        min_value=0.0,
        max_value=1.0,
        default_if_missing=0.0,
    ),
)

CHECKPOINT_FEATURE_COLUMNS: tuple[str, ...] = tuple(s.name for s in CHECKPOINT_FEATURE_SPECS)


def assert_no_checkpoint_leakage(feature_columns: list[str] | tuple[str, ...]) -> None:
    """Raise ValueError if any prohibited column appears in *feature_columns*."""
    leaking = sorted(set(feature_columns) & CHECKPOINT_PROHIBITED_LEAKAGE_COLUMNS)
    if leaking:
        raise ValueError(f"Checkpoint leakage detected: prohibited columns: {leaking}")

