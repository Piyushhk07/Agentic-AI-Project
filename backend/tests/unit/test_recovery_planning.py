"""Unit tests for deterministic recovery strategy catalogue and risk evaluation engine."""

from __future__ import annotations

import pytest

from app.services.recovery.recovery_service import compute_proposal_content_hash
from app.services.recovery.risk_evaluator import RiskEvaluator
from app.services.recovery.strategy_catalogue import (
    STRATEGY_CATALOGUE,
    FallbackRegistry,
    select_strategy,
)


@pytest.mark.parametrize(
    ("category", "expected_strategy"),
    [
        ("tool_timeout", "retry_bounded_backoff"),
        ("api_failure", "retry_exponential_backoff"),
        ("rate_limit_exhaustion", "apply_cooldown_and_reduce_rate"),
        ("repeated_tool_failures", "suspend_tool_and_inspect"),
        ("invalid_tool_response", "retry_with_response_validation"),
        ("dependency_failure", "check_dependency_and_defer"),
        ("infinite_loop", "halt_and_enforce_step_limit"),
        ("resource_exhaustion", "reduce_concurrency_and_pause_noncritical"),
        ("partial_failure", "selective_failed_step_retry_review"),
        ("unknown", "manual_investigation"),
        ("predicted_risk", "manual_investigation"),
        ("transient_recovery", "manual_investigation"),
    ],
)
def test_strategy_selection_for_all_failure_categories(
    category: str, expected_strategy: str
) -> None:
    spec = select_strategy(
        failure_category=category,
        evidence_confidence=0.80,
        has_supporting_evidence=True,
    )
    assert spec.strategy_id == expected_strategy


def test_insufficient_evidence_falls_back_to_manual_investigation() -> None:
    spec_no_ev = select_strategy("tool_timeout", evidence_confidence=0.85, has_supporting_evidence=False)
    spec_low_conf = select_strategy("tool_timeout", evidence_confidence=0.25, has_supporting_evidence=True)
    assert spec_no_ev.strategy_id == "manual_investigation"
    assert spec_low_conf.strategy_id == "manual_investigation"


def test_fallback_tool_and_endpoint_require_explicit_registration() -> None:
    empty_reg = FallbackRegistry()
    # Preferred switch_alternative_tool without registration falls back to manual_investigation
    spec = select_strategy(
        "tool_timeout",
        evidence_confidence=0.85,
        has_supporting_evidence=True,
        fallback_registry=empty_reg,
        affected_tool="search_web",
        preferred_strategy_id="switch_alternative_tool",
    )
    assert spec.strategy_id == "manual_investigation"

    # With explicit registration, switch_alternative_tool is selected
    reg = FallbackRegistry(
        alternative_tools={"search_web": "search_web_v2"},
        fallback_endpoints={"http_api": "https://backup.example.local"},
    )
    spec_tool = select_strategy(
        "tool_timeout",
        evidence_confidence=0.85,
        has_supporting_evidence=True,
        fallback_registry=reg,
        affected_tool="search_web",
    )
    assert spec_tool.strategy_id == "switch_alternative_tool"

    spec_ep = select_strategy(
        "api_failure",
        evidence_confidence=0.85,
        has_supporting_evidence=True,
        fallback_registry=reg,
        affected_dependency="http_api",
    )
    assert spec_ep.strategy_id == "switch_fallback_endpoint"


def test_risk_evaluator_produces_all_four_levels_and_blocks_critical() -> None:
    # LOW: manual_investigation
    low = RiskEvaluator.evaluate(STRATEGY_CATALOGUE["manual_investigation"], evidence_confidence=0.80)
    assert low.risk_level == "LOW"
    assert low.is_blocked is False

    # MEDIUM: check_dependency_and_defer (0.18 + 0.08 + 0.08 = 0.34)
    med = RiskEvaluator.evaluate(
        STRATEGY_CATALOGUE["check_dependency_and_defer"], evidence_confidence=0.80
    )
    assert med.risk_level == "MEDIUM"
    assert med.is_blocked is False

    # HIGH: reduce_concurrency_and_pause_noncritical + unverified preconditions + multi-exec + low conf (0.62)
    high = RiskEvaluator.evaluate(
        STRATEGY_CATALOGUE["reduce_concurrency_and_pause_noncritical"],
        evidence_confidence=0.20,
        preconditions_verifiable=False,
        affected_executions_count=3,
    )
    assert high.risk_level == "HIGH"
    assert high.is_blocked is False

    # CRITICAL: irreversible + data loss + no rollback (halt_and_enforce_step_limit)
    crit = RiskEvaluator.evaluate(
        STRATEGY_CATALOGUE["halt_and_enforce_step_limit"],
        evidence_confidence=0.70,
    )
    assert crit.risk_level == "CRITICAL"
    assert crit.is_blocked is True
    assert crit.approval_requirement == "blocked_manual_investigation_only"


def test_content_hash_detects_tampering() -> None:
    h1 = compute_proposal_content_hash("retry_bounded_backoff", "tool_timeout", ["p1"], ["ev1"], 0.16, "LOW")
    h2 = compute_proposal_content_hash("retry_bounded_backoff", "tool_timeout", ["p1"], ["ev1"], 0.90, "CRITICAL")
    assert h1 != h2
