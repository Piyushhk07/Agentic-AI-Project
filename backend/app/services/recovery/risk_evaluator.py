"""Deterministic Risk Evaluation Engine for Recovery Proposals (Task 1.6.1).

Computes transparent, server-side risk scores and levels (LOW, MEDIUM, HIGH,
CRITICAL) from strategy properties, scope, reversibility, data-loss potential,
rollback availability, and RCA evidence confidence.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.services.recovery.strategy_catalogue import RecoveryStrategySpec


@dataclass(frozen=True)
class RiskEvaluationResult:
    """Server-computed risk assessment for a recovery proposal."""

    risk_score: float
    risk_level: str
    approval_requirement: str
    is_blocked: bool
    risk_breakdown: dict[str, Any]


class RiskEvaluator:
    """Deterministic, transparent risk evaluator (never trusts client scores)."""

    @staticmethod
    def evaluate(
        strategy: RecoveryStrategySpec,
        evidence_confidence: float,
        preconditions_verifiable: bool = True,
        affected_executions_count: int = 1,
    ) -> RiskEvaluationResult:
        """Score a proposed strategy across 9 explicit risk factors."""
        breakdown: dict[str, float] = {
            "data_loss_potential": 0.30 if strategy.potential_data_loss else 0.0,
            "service_disruption": 0.18 if strategy.potential_service_disruption else 0.0,
            "irreversibility": 0.22 if not strategy.reversible else 0.0,
            "external_service_impact": 0.08 if strategy.affects_external_services else 0.0,
            "execution_state_mutation": 0.08 if strategy.changes_execution_state else 0.0,
            "missing_rollback": 0.15 if not strategy.rollback_available else 0.0,
            "unverified_preconditions": 0.10 if not preconditions_verifiable else 0.0,
            "low_evidence_confidence": round(max(0.0, (0.75 - evidence_confidence) * 0.20), 4),
            "multi_execution_blast_radius": (
                0.15 if affected_executions_count > 1 else 0.0
            ),
        }

        raw_score = sum(breakdown.values())
        risk_score = round(min(1.0, max(0.0, raw_score)), 4)

        if risk_score >= 0.80 or (
            strategy.potential_data_loss and not strategy.reversible and not strategy.rollback_available
        ):
            risk_level = "CRITICAL"
            approval_requirement = "blocked_manual_investigation_only"
            is_blocked = True
        elif risk_score >= 0.60:
            risk_level = "HIGH"
            approval_requirement = "explicit_approval_with_warning"
            is_blocked = False
        elif risk_score >= 0.30:
            risk_level = "MEDIUM"
            approval_requirement = "explicit_human_approval_required"
            is_blocked = False
        else:
            risk_level = "LOW"
            approval_requirement = "human_approval_required"
            is_blocked = False

        return RiskEvaluationResult(
            risk_score=risk_score,
            risk_level=risk_level,
            approval_requirement=approval_requirement,
            is_blocked=is_blocked,
            risk_breakdown={
                "factors": breakdown,
                "formula": "bounded sum of deterministic risk factors (not a calibrated probability)",
            },
        )

