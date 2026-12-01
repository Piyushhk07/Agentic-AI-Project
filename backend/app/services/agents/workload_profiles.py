"""Agent Archetype and Tool Profiles for Multi-Agent Synthetic Workloads.

Defines configurable profiles for the 5 agent archetypes (`react`, `langgraph`,
`openai_functions`, `crewai`, `custom`) and 7 simulated tools (`search_web`,
`query_db`, `http_api`, `file_processor`, `vector_retrieve`, `code_exec`,
`external_service`), plus temporal workload regime multipliers.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

ArchetypeType = Literal["react", "langgraph", "openai_functions", "crewai", "custom"]
ToolNameType = Literal[
    "search_web",
    "query_db",
    "http_api",
    "file_processor",
    "vector_retrieve",
    "code_exec",
    "external_service",
]
WorkloadRegimeType = Literal["normal", "burst", "degraded", "incident", "recovery"]

ExpandedScenarioType = Literal[
    "normal_success",
    "slow_success",
    "tool_timeout",
    "api_failure",
    "rate_limit",
    "repeated_tool_failures",
    "partial_failure",
    "recovery_after_transient_failure",
    "recovery_failure",
    "cascading_dependency_failure",
    "high_concurrency_workload",
    "resource_pressure",
    "invalid_tool_response",
    "agent_reasoning_loop",
    "near_miss_degradation",
]

ALL_SCENARIOS: tuple[ExpandedScenarioType, ...] = (
    "normal_success",
    "slow_success",
    "tool_timeout",
    "api_failure",
    "rate_limit",
    "repeated_tool_failures",
    "partial_failure",
    "recovery_after_transient_failure",
    "recovery_failure",
    "cascading_dependency_failure",
    "high_concurrency_workload",
    "resource_pressure",
    "invalid_tool_response",
    "agent_reasoning_loop",
    "near_miss_degradation",
)


@dataclass(frozen=True)
class ToolProfile:
    """Latency, timeout, error, rate-limit, and retry profile for a simulated tool."""

    name: ToolNameType
    mean_latency_ms: float
    sigma: float
    timeout_ms: int
    base_error_rate: float
    rate_limit_sensitivity: float
    max_retries: int


@dataclass(frozen=True)
class AgentArchetypeProfile:
    """Execution structure and workload characteristics for an agent archetype."""

    archetype: ArchetypeType
    variant_count: int
    min_steps: int
    max_steps: int
    expected_steps: int
    mean_step_overhead_ms: float
    timeout_ms: int
    max_retries: int
    preferred_tools: tuple[ToolNameType, ...]
    step_sequence: tuple[str, ...]
    avg_tokens_per_llm_step: int


@dataclass(frozen=True)
class RegimeModifiers:
    """Latency, error, and concurrency multipliers for a temporal workload regime."""

    regime: WorkloadRegimeType
    latency_multiplier: float
    error_multiplier: float
    burst_concurrency_boost: int
    affected_tool: ToolNameType | None = None


TOOL_PROFILES: dict[ToolNameType, ToolProfile] = {
    "search_web": ToolProfile(
        name="search_web",
        mean_latency_ms=340.0,
        sigma=0.45,
        timeout_ms=8_000,
        base_error_rate=0.04,
        rate_limit_sensitivity=0.60,
        max_retries=2,
    ),
    "query_db": ToolProfile(
        name="query_db",
        mean_latency_ms=180.0,
        sigma=0.35,
        timeout_ms=5_000,
        base_error_rate=0.02,
        rate_limit_sensitivity=0.25,
        max_retries=2,
    ),
    "http_api": ToolProfile(
        name="http_api",
        mean_latency_ms=420.0,
        sigma=0.50,
        timeout_ms=10_000,
        base_error_rate=0.055,
        rate_limit_sensitivity=0.85,
        max_retries=3,
    ),
    "file_processor": ToolProfile(
        name="file_processor",
        mean_latency_ms=550.0,
        sigma=0.55,
        timeout_ms=15_000,
        base_error_rate=0.035,
        rate_limit_sensitivity=0.10,
        max_retries=1,
    ),
    "vector_retrieve": ToolProfile(
        name="vector_retrieve",
        mean_latency_ms=210.0,
        sigma=0.30,
        timeout_ms=4_000,
        base_error_rate=0.015,
        rate_limit_sensitivity=0.15,
        max_retries=1,
    ),
    "code_exec": ToolProfile(
        name="code_exec",
        mean_latency_ms=680.0,
        sigma=0.65,
        timeout_ms=12_000,
        base_error_rate=0.07,
        rate_limit_sensitivity=0.20,
        max_retries=0,
    ),
    "external_service": ToolProfile(
        name="external_service",
        mean_latency_ms=750.0,
        sigma=0.60,
        timeout_ms=15_000,
        base_error_rate=0.06,
        rate_limit_sensitivity=0.70,
        max_retries=2,
    ),
}

ARCHETYPE_PROFILES: dict[ArchetypeType, AgentArchetypeProfile] = {
    "react": AgentArchetypeProfile(
        archetype="react",
        variant_count=2,
        min_steps=4,
        max_steps=10,
        expected_steps=6,
        mean_step_overhead_ms=180.0,
        timeout_ms=30_000,
        max_retries=2,
        preferred_tools=("search_web", "http_api", "file_processor"),
        step_sequence=("plan", "tool_call", "reflect", "tool_call", "generate", "finalize"),
        avg_tokens_per_llm_step=420,
    ),
    "langgraph": AgentArchetypeProfile(
        archetype="langgraph",
        variant_count=2,
        min_steps=5,
        max_steps=12,
        expected_steps=7,
        mean_step_overhead_ms=220.0,
        timeout_ms=45_000,
        max_retries=3,
        preferred_tools=("vector_retrieve", "query_db", "search_web", "external_service"),
        step_sequence=("plan", "retrieve", "tool_call", "validate", "reflect", "generate", "finalize"),
        avg_tokens_per_llm_step=510,
    ),
    "openai_functions": AgentArchetypeProfile(
        archetype="openai_functions",
        variant_count=2,
        min_steps=3,
        max_steps=6,
        expected_steps=4,
        mean_step_overhead_ms=150.0,
        timeout_ms=25_000,
        max_retries=2,
        preferred_tools=("http_api", "query_db", "code_exec"),
        step_sequence=("plan", "tool_call", "generate", "finalize"),
        avg_tokens_per_llm_step=360,
    ),
    "crewai": AgentArchetypeProfile(
        archetype="crewai",
        variant_count=2,
        min_steps=6,
        max_steps=14,
        expected_steps=9,
        mean_step_overhead_ms=300.0,
        timeout_ms=60_000,
        max_retries=2,
        preferred_tools=("search_web", "vector_retrieve", "file_processor", "external_service"),
        step_sequence=("plan", "retrieve", "tool_call", "aggregate", "reflect", "generate", "finalize"),
        avg_tokens_per_llm_step=640,
    ),
    "custom": AgentArchetypeProfile(
        archetype="custom",
        variant_count=2,
        min_steps=2,
        max_steps=5,
        expected_steps=4,
        mean_step_overhead_ms=120.0,
        timeout_ms=20_000,
        max_retries=1,
        preferred_tools=("query_db", "code_exec", "file_processor"),
        step_sequence=("plan", "tool_call", "validate", "finalize"),
        avg_tokens_per_llm_step=280,
    ),
}

REGIME_MODIFIERS: dict[WorkloadRegimeType, RegimeModifiers] = {
    "normal": RegimeModifiers("normal", latency_multiplier=1.0, error_multiplier=1.0, burst_concurrency_boost=0),
    "burst": RegimeModifiers("burst", latency_multiplier=1.35, error_multiplier=1.25, burst_concurrency_boost=6),
    "degraded": RegimeModifiers(
        "degraded",
        latency_multiplier=1.8,
        error_multiplier=1.7,
        burst_concurrency_boost=2,
        affected_tool="http_api",
    ),
    "incident": RegimeModifiers(
        "incident",
        latency_multiplier=2.5,
        error_multiplier=3.0,
        burst_concurrency_boost=3,
        affected_tool="external_service",
    ),
    "recovery": RegimeModifiers("recovery", latency_multiplier=1.15, error_multiplier=1.1, burst_concurrency_boost=0),
}

