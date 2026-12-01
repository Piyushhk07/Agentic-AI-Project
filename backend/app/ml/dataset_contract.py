"""ML Dataset Contract, Prediction Target, and Feature Registry.

Defines the formal point-in-time prediction contract for execution failure
prediction and anomaly detection, including:
- Exact prediction timestamp (`prediction_time = execution.started_at`).
- Binary target label definition (`target_will_fail`).
- Eligible vs. excluded execution statuses.
- Complete 25-feature registry with source tables, types, bounds, and
  point-in-time availability guarantees.
- Explicit prohibited leakage columns list for automated leakage auditing.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

DATASET_VERSION = "1.0.0"
FEATURE_SCHEMA_VERSION = "1.0.0"

# ---------------------------------------------------------------------------
# Prediction Contract: Target & Eligibility
# ---------------------------------------------------------------------------

TARGET_COLUMN = "target_will_fail"

# Terminal statuses eligible for supervised binary classification
FAILURE_STATUSES: frozenset[str] = frozenset({"failed", "timeout"})
SUCCESS_STATUSES: frozenset[str] = frozenset({"succeeded"})
ELIGIBLE_STATUSES: frozenset[str] = FAILURE_STATUSES | SUCCESS_STATUSES

# Excluded from supervised training (never mapped to 0 or 1)
EXCLUDED_STATUSES: frozenset[str] = frozenset({"cancelled", "pending", "running"})

# Metadata columns carried for evaluation/traceability ONLY (never model inputs)
METADATA_COLUMNS: tuple[str, ...] = (
    "execution_id",
    "agent_id",
    "task_id",
    "prediction_time",
    "status",
    "completed_at",
    "duration_ms",
)

# Columns that MUST NEVER appear in the model feature matrix X
PROHIBITED_LEAKAGE_COLUMNS: frozenset[str] = frozenset(
    {
        "status",
        "completed_at",
        "duration_ms",
        "error_message",
        "outcome",
        "target_will_fail",
        "final_tool_success",
        "post_execution_telemetry",
        "total_tokens_after_completion",
        "future_failure_rate",
    }
)

AGENT_TYPE_ENCODING: dict[str, int] = {
    "langgraph": 0,
    "react": 1,
    "custom": 2,
    "openai_functions": 3,
    "crewai": 4,
}


# ---------------------------------------------------------------------------
# Feature Registry
# ---------------------------------------------------------------------------

FeatureCategory = Literal[
    "execution_context",
    "historical_performance",
    "tool_behaviour",
    "telemetry_derived",
    "temporal",
]


@dataclass(frozen=True)
class FeatureSpec:
    """Metadata specification for a single engineered ML feature."""

    name: str
    dtype: Literal["int64", "float64"]
    category: FeatureCategory
    source_table: str
    availability_rule: str
    description: str
    min_value: float | None = 0.0
    max_value: float | None = None
    default_if_missing: float = 0.0


FEATURE_SPECS: tuple[FeatureSpec, ...] = (
    # A. Execution Context Features (5)
    FeatureSpec(
        name="agent_type_code",
        dtype="int64",
        category="execution_context",
        source_table="agents.type",
        availability_rule="Known at agent registration before execution.started_at",
        description="Deterministic integer encoding of agent.type (-1 if unknown)",
        min_value=-1.0,
        max_value=10.0,
        default_if_missing=-1.0,
    ),
    FeatureSpec(
        name="config_key_count",
        dtype="int64",
        category="execution_context",
        source_table="agents.config",
        availability_rule="Known from agent.config at execution.started_at",
        description="Number of top-level keys in agent.config JSONB",
        min_value=0.0,
        default_if_missing=0.0,
    ),
    FeatureSpec(
        name="config_has_expected_steps",
        dtype="int64",
        category="execution_context",
        source_table="agents.config",
        availability_rule="Known from agent.config at execution.started_at",
        description="Binary flag (1/0) indicating if expected_steps is configured",
        min_value=0.0,
        max_value=1.0,
        default_if_missing=0.0,
    ),
    FeatureSpec(
        name="concurrent_executions_at_start",
        dtype="int64",
        category="execution_context",
        source_table="executions",
        availability_rule="Other executions with started_at <= T and (completed_at IS NULL or completed_at > T)",
        description="Number of active in-flight executions at prediction_time T",
        min_value=0.0,
        default_if_missing=0.0,
    ),
    FeatureSpec(
        name="agent_age_hours",
        dtype="float64",
        category="execution_context",
        source_table="agents.created_at",
        availability_rule="(T - agent.created_at) at execution.started_at = T",
        description="Age of the agent in hours at prediction_time T",
        min_value=0.0,
        default_if_missing=0.0,
    ),
    # B. Historical Performance Features (6)
    FeatureSpec(
        name="hist_exec_count",
        dtype="int64",
        category="historical_performance",
        source_table="executions",
        availability_rule="Same agent executions with completed_at < T within lookback window",
        description="Count of prior terminal executions completed before T",
        min_value=0.0,
        default_if_missing=0.0,
    ),
    FeatureSpec(
        name="hist_success_rate",
        dtype="float64",
        category="historical_performance",
        source_table="executions.status",
        availability_rule="Same agent executions with completed_at < T within lookback window",
        description="Fraction of prior completed executions with status='succeeded'",
        min_value=0.0,
        max_value=1.0,
        default_if_missing=0.0,
    ),
    FeatureSpec(
        name="hist_failure_rate",
        dtype="float64",
        category="historical_performance",
        source_table="executions.status",
        availability_rule="Same agent executions with completed_at < T within lookback window",
        description="Fraction of prior completed executions with status in ('failed','timeout')",
        min_value=0.0,
        max_value=1.0,
        default_if_missing=0.0,
    ),
    FeatureSpec(
        name="hist_timeout_rate",
        dtype="float64",
        category="historical_performance",
        source_table="executions.status",
        availability_rule="Same agent executions with completed_at < T within lookback window",
        description="Fraction of prior completed executions with status='timeout'",
        min_value=0.0,
        max_value=1.0,
        default_if_missing=0.0,
    ),
    FeatureSpec(
        name="hist_avg_duration_ms",
        dtype="float64",
        category="historical_performance",
        source_table="executions.started_at, completed_at",
        availability_rule="Same agent executions with completed_at < T within lookback window",
        description="Mean duration (ms) of prior completed executions",
        min_value=0.0,
        default_if_missing=0.0,
    ),
    FeatureSpec(
        name="hist_p95_duration_ms",
        dtype="float64",
        category="historical_performance",
        source_table="executions.started_at, completed_at",
        availability_rule="Same agent executions with completed_at < T within lookback window",
        description="95th percentile duration (ms) of prior completed executions",
        min_value=0.0,
        default_if_missing=0.0,
    ),
    # C. Historical Tool Behaviour Features (5)
    FeatureSpec(
        name="hist_tool_call_count",
        dtype="int64",
        category="tool_behaviour",
        source_table="tool_calls",
        availability_rule="Tool calls of same agent whose outcome is known before T (called_at + latency_ms < T)",
        description="Count of prior completed tool calls before T",
        min_value=0.0,
        default_if_missing=0.0,
    ),
    FeatureSpec(
        name="hist_tool_success_rate",
        dtype="float64",
        category="tool_behaviour",
        source_table="tool_calls.success",
        availability_rule="Tool calls of same agent whose outcome is known before T (called_at + latency_ms < T)",
        description="Fraction of prior completed tool calls with success=True",
        min_value=0.0,
        max_value=1.0,
        default_if_missing=0.0,
    ),
    FeatureSpec(
        name="hist_tool_avg_latency_ms",
        dtype="float64",
        category="tool_behaviour",
        source_table="tool_calls.latency_ms",
        availability_rule="Tool calls of same agent with called_at + latency_ms < T and latency_ms IS NOT NULL",
        description="Mean latency (ms) of prior completed non-NULL tool calls",
        min_value=0.0,
        default_if_missing=0.0,
    ),
    FeatureSpec(
        name="hist_tool_timeout_rate",
        dtype="float64",
        category="tool_behaviour",
        source_table="tool_calls.error_message",
        availability_rule="Tool calls of same agent whose outcome is known before T (called_at + latency_ms < T)",
        description="Fraction of prior completed tool calls with timeout error message",
        min_value=0.0,
        max_value=1.0,
        default_if_missing=0.0,
    ),
    FeatureSpec(
        name="hist_unique_tools_count",
        dtype="int64",
        category="tool_behaviour",
        source_table="tool_calls.tool_name",
        availability_rule="Tool calls of same agent whose outcome is known before T (called_at + latency_ms < T)",
        description="Distinct tool names completed by this agent before T",
        min_value=0.0,
        default_if_missing=0.0,
    ),
    # D. Historical Telemetry-Derived Features (5)
    FeatureSpec(
        name="hist_telemetry_event_count",
        dtype="int64",
        category="telemetry_derived",
        source_table="telemetry_events",
        availability_rule="Telemetry events of same agent with created_at < T within lookback window",
        description="Count of prior telemetry events before T",
        min_value=0.0,
        default_if_missing=0.0,
    ),
    FeatureSpec(
        name="hist_error_event_rate",
        dtype="float64",
        category="telemetry_derived",
        source_table="telemetry_events.severity",
        availability_rule="Telemetry events of same agent with created_at < T within lookback window",
        description="Fraction of prior telemetry events with severity in ('error','critical')",
        min_value=0.0,
        max_value=1.0,
        default_if_missing=0.0,
    ),
    FeatureSpec(
        name="hist_warning_event_rate",
        dtype="float64",
        category="telemetry_derived",
        source_table="telemetry_events.severity",
        availability_rule="Telemetry events of same agent with created_at < T within lookback window",
        description="Fraction of prior telemetry events with severity='warning'",
        min_value=0.0,
        max_value=1.0,
        default_if_missing=0.0,
    ),
    FeatureSpec(
        name="hist_rate_limit_count",
        dtype="int64",
        category="telemetry_derived",
        source_table="telemetry_events.event_type",
        availability_rule="Telemetry events of same agent with created_at < T within lookback window",
        description="Count of prior rate_limit_hit telemetry events before T",
        min_value=0.0,
        default_if_missing=0.0,
    ),
    FeatureSpec(
        name="hist_avg_tokens_per_event",
        dtype="float64",
        category="telemetry_derived",
        source_table="telemetry_events.payload",
        availability_rule="token_count events of same agent with created_at < T within lookback window",
        description="Mean valid total_tokens across prior token_count events before T",
        min_value=0.0,
        default_if_missing=0.0,
    ),
    # E. Temporal & Workload Features (4)
    FeatureSpec(
        name="hour_of_day_utc",
        dtype="int64",
        category="temporal",
        source_table="executions.started_at",
        availability_rule="Derived from UTC started_at at prediction_time T",
        description="UTC hour of day (0-23) at prediction_time T",
        min_value=0.0,
        max_value=23.0,
        default_if_missing=0.0,
    ),
    FeatureSpec(
        name="day_of_week_utc",
        dtype="int64",
        category="temporal",
        source_table="executions.started_at",
        availability_rule="Derived from UTC started_at at prediction_time T",
        description="UTC day of week (0=Monday..6=Sunday) at prediction_time T",
        min_value=0.0,
        max_value=6.0,
        default_if_missing=0.0,
    ),
    FeatureSpec(
        name="recent_exec_count_1h",
        dtype="int64",
        category="temporal",
        source_table="executions",
        availability_rule="Platform-wide executions with started_at in [T - 1h, T)",
        description="Platform-wide execution launches in the 1 hour preceding T",
        min_value=0.0,
        default_if_missing=0.0,
    ),
    FeatureSpec(
        name="recent_failure_rate_1h",
        dtype="float64",
        category="temporal",
        source_table="executions",
        availability_rule="Platform-wide executions with completed_at in [T - 1h, T)",
        description="Platform-wide failure rate of executions completed in [T - 1h, T)",
        min_value=0.0,
        max_value=1.0,
        default_if_missing=0.0,
    ),
)

FEATURE_COLUMNS: tuple[str, ...] = tuple(spec.name for spec in FEATURE_SPECS)
FEATURE_SPEC_BY_NAME: dict[str, FeatureSpec] = {spec.name: spec for spec in FEATURE_SPECS}

