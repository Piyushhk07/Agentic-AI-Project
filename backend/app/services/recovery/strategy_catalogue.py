"""Deterministic Recovery Strategy Catalogue & Fallback Registry (Task 1.6.1).

Defines safe, precondition-checked recovery strategies for each RCA failure
category without inventing unverified tool/endpoint fallbacks.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class FallbackRegistry:
    """Explicit registry of verified alternative tools and fallback endpoints."""

    alternative_tools: dict[str, str] = field(default_factory=dict)
    fallback_endpoints: dict[str, str] = field(default_factory=dict)
    fallback_dependencies: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class RecoveryStrategySpec:
    """Metadata and safety properties for a deterministic recovery strategy."""

    strategy_id: str
    supported_failure_categories: tuple[str, ...]
    description: str
    preconditions: tuple[str, ...]
    expected_benefit: str
    potential_side_effects: tuple[str, ...]
    required_permissions: tuple[str, ...]
    base_risk_classification: str
    approval_policy: str
    safe_without_extra_evidence: bool
    reversible: bool
    affects_external_services: bool
    changes_execution_state: bool
    potential_data_loss: bool
    potential_service_disruption: bool
    rollback_available: bool
    requires_fallback_tool: bool = False
    requires_fallback_endpoint: bool = False


STRATEGY_CATALOGUE: dict[str, RecoveryStrategySpec] = {
    "retry_bounded_backoff": RecoveryStrategySpec(
        strategy_id="retry_bounded_backoff",
        supported_failure_categories=("tool_timeout", "excessive_step_latency"),
        description="Retry the timed-out tool invocation with bounded exponential backoff (planning only).",
        preconditions=("Tool is idempotent", "Timeout is within configured upper bound"),
        expected_benefit="Recovers transient network or upstream latency spikes without full execution restart.",
        potential_side_effects=("Adds bounded latency", "May repeat idempotent read request"),
        required_permissions=("recovery:propose", "recovery:approve"),
        base_risk_classification="LOW",
        approval_policy="human_approval_required",
        safe_without_extra_evidence=True,
        reversible=True,
        affects_external_services=True,
        changes_execution_state=True,
        potential_data_loss=False,
        potential_service_disruption=False,
        rollback_available=True,
    ),
    "switch_alternative_tool": RecoveryStrategySpec(
        strategy_id="switch_alternative_tool",
        supported_failure_categories=("tool_timeout", "repeated_tool_failures"),
        description="Route subsequent calls to an explicitly registered alternative tool.",
        preconditions=("Alternative tool exists in FallbackRegistry", "Output schema compatible"),
        expected_benefit="Bypasses degraded or failing tool provider.",
        potential_side_effects=("Minor result variance across providers",),
        required_permissions=("recovery:propose", "recovery:approve"),
        base_risk_classification="MEDIUM",
        approval_policy="explicit_human_approval_required",
        safe_without_extra_evidence=False,
        reversible=True,
        affects_external_services=True,
        changes_execution_state=True,
        potential_data_loss=False,
        potential_service_disruption=False,
        rollback_available=True,
        requires_fallback_tool=True,
    ),
    "retry_exponential_backoff": RecoveryStrategySpec(
        strategy_id="retry_exponential_backoff",
        supported_failure_categories=("api_failure",),
        description="Retry failed HTTP/API call with exponential backoff and jitter.",
        preconditions=("HTTP 5xx or transient transport error", "Idempotent request"),
        expected_benefit="Resolves transient API gateway or upstream 5xx errors.",
        potential_side_effects=("Delayed completion",),
        required_permissions=("recovery:propose", "recovery:approve"),
        base_risk_classification="LOW",
        approval_policy="human_approval_required",
        safe_without_extra_evidence=True,
        reversible=True,
        affects_external_services=True,
        changes_execution_state=True,
        potential_data_loss=False,
        potential_service_disruption=False,
        rollback_available=True,
    ),
    "switch_fallback_endpoint": RecoveryStrategySpec(
        strategy_id="switch_fallback_endpoint",
        supported_failure_categories=("api_failure", "dependency_failure"),
        description="Route API/dependency traffic to an explicitly registered fallback endpoint.",
        preconditions=("Fallback endpoint registered in FallbackRegistry", "Health check green"),
        expected_benefit="Restores availability during primary endpoint outage.",
        potential_side_effects=("Cross-region latency or quota shift",),
        required_permissions=("recovery:propose", "recovery:approve"),
        base_risk_classification="MEDIUM",
        approval_policy="explicit_human_approval_required",
        safe_without_extra_evidence=False,
        reversible=True,
        affects_external_services=True,
        changes_execution_state=True,
        potential_data_loss=False,
        potential_service_disruption=True,
        rollback_available=True,
        requires_fallback_endpoint=True,
    ),
    "apply_cooldown_and_reduce_rate": RecoveryStrategySpec(
        strategy_id="apply_cooldown_and_reduce_rate",
        supported_failure_categories=("rate_limit_exhaustion",),
        description="Apply cooldown window (honoring retry-after when present) and throttle request rate.",
        preconditions=("HTTP 429 or rate-limit signal observed",),
        expected_benefit="Prevents continued quota exhaustion and cascading 429 failures.",
        potential_side_effects=("Increased queue wait time",),
        required_permissions=("recovery:propose", "recovery:approve"),
        base_risk_classification="LOW",
        approval_policy="human_approval_required",
        safe_without_extra_evidence=True,
        reversible=True,
        affects_external_services=True,
        changes_execution_state=True,
        potential_data_loss=False,
        potential_service_disruption=False,
        rollback_available=True,
    ),
    "suspend_tool_and_inspect": RecoveryStrategySpec(
        strategy_id="suspend_tool_and_inspect",
        supported_failure_categories=("repeated_tool_failures",),
        description="Temporarily suspend the repeatedly failing tool and request human inspection.",
        preconditions=("Repeated tool failures >= 2 confirmed",),
        expected_benefit="Stops wasted retries and protects downstream tool quotas.",
        potential_side_effects=("Affected workflow pauses until tool is restored",),
        required_permissions=("recovery:propose", "recovery:approve"),
        base_risk_classification="HIGH",
        approval_policy="explicit_approval_with_warning",
        safe_without_extra_evidence=False,
        reversible=True,
        affects_external_services=False,
        changes_execution_state=True,
        potential_data_loss=False,
        potential_service_disruption=True,
        rollback_available=True,
    ),
    "retry_with_response_validation": RecoveryStrategySpec(
        strategy_id="retry_with_response_validation",
        supported_failure_categories=("invalid_tool_response",),
        description="Retry tool call with strict schema validation and escalate if malformed again.",
        preconditions=("Schema validation failure observed",),
        expected_benefit="Recovers transient truncated/malformed payloads without silent corruption.",
        potential_side_effects=("May still require human schema update if upstream changed",),
        required_permissions=("recovery:propose", "recovery:approve"),
        base_risk_classification="MEDIUM",
        approval_policy="explicit_human_approval_required",
        safe_without_extra_evidence=False,
        reversible=True,
        affects_external_services=True,
        changes_execution_state=True,
        potential_data_loss=False,
        potential_service_disruption=False,
        rollback_available=True,
    ),
    "check_dependency_and_defer": RecoveryStrategySpec(
        strategy_id="check_dependency_and_defer",
        supported_failure_categories=("dependency_failure",),
        description="Verify downstream dependency health and defer execution until dependency recovers.",
        preconditions=("Downstream dependency error observed",),
        expected_benefit="Avoids repeated failures against an unhealthy external dependency.",
        potential_side_effects=("Execution completion delayed",),
        required_permissions=("recovery:propose", "recovery:approve"),
        base_risk_classification="MEDIUM",
        approval_policy="explicit_human_approval_required",
        safe_without_extra_evidence=False,
        reversible=True,
        affects_external_services=True,
        changes_execution_state=True,
        potential_data_loss=False,
        potential_service_disruption=True,
        rollback_available=True,
    ),
    "halt_and_enforce_step_limit": RecoveryStrategySpec(
        strategy_id="halt_and_enforce_step_limit",
        supported_failure_categories=("infinite_loop",),
        description="Stop further execution and enforce a strict max_steps ceiling pending human review.",
        preconditions=("Reasoning loop or excessive step count observed",),
        expected_benefit="Prevents runaway token spend and infinite agent loops.",
        potential_side_effects=("Terminates in-flight task without final answer",),
        required_permissions=("recovery:propose", "recovery:approve"),
        base_risk_classification="HIGH",
        approval_policy="explicit_approval_with_warning",
        safe_without_extra_evidence=False,
        reversible=False,
        affects_external_services=False,
        changes_execution_state=True,
        potential_data_loss=True,
        potential_service_disruption=True,
        rollback_available=False,
    ),
    "reduce_concurrency_and_pause_noncritical": RecoveryStrategySpec(
        strategy_id="reduce_concurrency_and_pause_noncritical",
        supported_failure_categories=("resource_exhaustion",),
        description="Reduce execution concurrency, pause noncritical workloads, and request infra review.",
        preconditions=("Token/memory/resource exhaustion observed",),
        expected_benefit="Stabilizes host RAM/VRAM and prevents cascading OOM failures.",
        potential_side_effects=("Degrades throughput for noncritical workloads",),
        required_permissions=("recovery:propose", "recovery:approve"),
        base_risk_classification="HIGH",
        approval_policy="explicit_approval_with_warning",
        safe_without_extra_evidence=False,
        reversible=True,
        affects_external_services=False,
        changes_execution_state=True,
        potential_data_loss=False,
        potential_service_disruption=True,
        rollback_available=True,
    ),
    "selective_failed_step_retry_review": RecoveryStrategySpec(
        strategy_id="selective_failed_step_retry_review",
        supported_failure_categories=("partial_failure",),
        description="Identify failed steps and require human review before replaying eligible failed steps.",
        preconditions=("Partial failure with identifiable failed step IDs", "Idempotency verified"),
        expected_benefit="Avoids re-executing already-succeeded steps.",
        potential_side_effects=("Partial state replay risk if side effects are non-idempotent",),
        required_permissions=("recovery:propose", "recovery:approve"),
        base_risk_classification="HIGH",
        approval_policy="explicit_approval_with_warning",
        safe_without_extra_evidence=False,
        reversible=False,
        affects_external_services=True,
        changes_execution_state=True,
        potential_data_loss=True,
        potential_service_disruption=True,
        rollback_available=False,
    ),
    "manual_investigation": RecoveryStrategySpec(
        strategy_id="manual_investigation",
        supported_failure_categories=("unknown", "predicted_risk", "transient_recovery"),
        description="Create a read-only manual investigation proposal; no automated remediation.",
        preconditions=("Human operator review",),
        expected_benefit="Ensures safe triage without risking destructive actions under uncertainty.",
        potential_side_effects=("None (read-only)",),
        required_permissions=("recovery:propose", "recovery:approve"),
        base_risk_classification="LOW",
        approval_policy="human_approval_required",
        safe_without_extra_evidence=True,
        reversible=True,
        affects_external_services=False,
        changes_execution_state=False,
        potential_data_loss=False,
        potential_service_disruption=False,
        rollback_available=True,
    ),
}


def select_strategy(
    failure_category: str,
    evidence_confidence: float,
    has_supporting_evidence: bool,
    fallback_registry: FallbackRegistry | None = None,
    affected_tool: str | None = None,
    affected_dependency: str | None = None,
    preferred_strategy_id: str | None = None,
) -> RecoveryStrategySpec:
    """Deterministically select the safest applicable recovery strategy."""
    reg = fallback_registry or FallbackRegistry()

    if not has_supporting_evidence or evidence_confidence < 0.40:
        return STRATEGY_CATALOGUE["manual_investigation"]

    if preferred_strategy_id and preferred_strategy_id in STRATEGY_CATALOGUE:
        cand = STRATEGY_CATALOGUE[preferred_strategy_id]
        if failure_category in cand.supported_failure_categories:
            if cand.requires_fallback_tool and (
                not affected_tool or affected_tool not in reg.alternative_tools
            ):
                return STRATEGY_CATALOGUE["manual_investigation"]
            if cand.requires_fallback_endpoint and (
                not affected_dependency or affected_dependency not in reg.fallback_endpoints
            ):
                return STRATEGY_CATALOGUE["manual_investigation"]
            return cand

    if failure_category in ("tool_timeout", "excessive_step_latency"):
        if affected_tool and affected_tool in reg.alternative_tools:
            return STRATEGY_CATALOGUE["switch_alternative_tool"]
        return STRATEGY_CATALOGUE["retry_bounded_backoff"]

    if failure_category == "api_failure":
        if affected_dependency and affected_dependency in reg.fallback_endpoints:
            return STRATEGY_CATALOGUE["switch_fallback_endpoint"]
        return STRATEGY_CATALOGUE["retry_exponential_backoff"]

    if failure_category == "rate_limit_exhaustion":
        return STRATEGY_CATALOGUE["apply_cooldown_and_reduce_rate"]

    if failure_category == "repeated_tool_failures":
        if affected_tool and affected_tool in reg.alternative_tools:
            return STRATEGY_CATALOGUE["switch_alternative_tool"]
        return STRATEGY_CATALOGUE["suspend_tool_and_inspect"]

    if failure_category == "invalid_tool_response":
        return STRATEGY_CATALOGUE["retry_with_response_validation"]

    if failure_category == "dependency_failure":
        if affected_dependency and affected_dependency in reg.fallback_endpoints:
            return STRATEGY_CATALOGUE["switch_fallback_endpoint"]
        return STRATEGY_CATALOGUE["check_dependency_and_defer"]

    if failure_category == "infinite_loop":
        return STRATEGY_CATALOGUE["halt_and_enforce_step_limit"]

    if failure_category == "resource_exhaustion":
        return STRATEGY_CATALOGUE["reduce_concurrency_and_pause_noncritical"]

    if failure_category == "partial_failure":
        return STRATEGY_CATALOGUE["selective_failed_step_retry_review"]

    return STRATEGY_CATALOGUE["manual_investigation"]

