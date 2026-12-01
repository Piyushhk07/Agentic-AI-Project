"""Sandboxed Simulator Recovery Adapters, Registry, and Verification (Task 1.6.2).

Executes ONLY explicitly registered simulator handlers against an isolated
per-execution sandbox state. Never runs shell commands, arbitrary Python, or
external network/service calls.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from app.services.recovery.strategy_catalogue import FallbackRegistry


@dataclass
class SimulatorSandboxState:
    """Isolated in-memory simulator state for sandboxed recovery actions."""

    tool_timeouts_ms: dict[str, dict[str, int]] = field(default_factory=dict)
    cooldowns: dict[str, dict[str, Any]] = field(default_factory=dict)
    fallback_selections: dict[str, dict[str, str]] = field(default_factory=dict)
    suspended_tools: dict[str, dict[str, datetime]] = field(default_factory=dict)
    manual_investigations: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    retry_outcomes: dict[str, dict[str, Any]] = field(default_factory=dict)

    def snapshot_for_execution(self, execution_id: str) -> dict[str, Any]:
        return {
            "tool_timeouts_ms": dict(self.tool_timeouts_ms.get(execution_id, {})),
            "cooldowns": dict(self.cooldowns.get(execution_id, {})),
            "fallback_selections": dict(self.fallback_selections.get(execution_id, {})),
            "suspended_tools": {
                k: v.isoformat() for k, v in self.suspended_tools.get(execution_id, {}).items()
            },
        }


@dataclass(frozen=True)
class AdapterExecutionResult:
    """Result returned by a sandboxed simulator recovery adapter."""

    status: str  # succeeded | failed | requires_manual_intervention
    reversible: bool
    prior_state: dict[str, Any]
    outcome: dict[str, Any]
    error_message: str | None = None


@dataclass(frozen=True)
class VerificationResult:
    """Structured post-execution verification outcome."""

    verification_status: str  # verified_success | verified_failure | inconclusive | not_applicable
    verification_method: str
    expected_outcome: str
    actual_outcome: str
    supporting_evidence: dict[str, Any]
    verified_at: datetime


@dataclass(frozen=True)
class RollbackResult:
    """Structured rollback outcome for reversible simulator actions."""

    rollback_status: str  # rolled_back | rollback_failed | unsupported
    expected_restored_state: dict[str, Any]
    actual_restored_state: dict[str, Any]
    verified: bool
    message: str


class RecoveryExecutionAdapter(Protocol):
    """Protocol implemented by all sandboxed simulator recovery adapters."""

    strategy_id: str
    reversible: bool

    def check_preconditions(
        self,
        execution_id: uuid.UUID,
        context: dict[str, Any],
        fallback_registry: FallbackRegistry,
    ) -> tuple[bool, str | None]: ...

    async def execute(
        self,
        execution_id: uuid.UUID,
        sandbox: SimulatorSandboxState,
        context: dict[str, Any],
        fallback_registry: FallbackRegistry,
    ) -> AdapterExecutionResult: ...

    async def rollback(
        self,
        execution_id: uuid.UUID,
        sandbox: SimulatorSandboxState,
        prior_state: dict[str, Any],
    ) -> RollbackResult: ...


class _BoundedRetryAdapter:
    """Simulates bounded tool/API retry with exponential backoff."""

    def __init__(self, strategy_id: str) -> None:
        self.strategy_id = strategy_id
        self.reversible = False

    def check_preconditions(
        self,
        _execution_id: uuid.UUID,
        context: dict[str, Any],
        _fallback_registry: FallbackRegistry,
    ) -> tuple[bool, str | None]:
        if context.get("force_precondition_fail"):
            return False, "Simulated precondition check failed"
        return True, None

    async def execute(
        self,
        execution_id: uuid.UUID,
        sandbox: SimulatorSandboxState,
        context: dict[str, Any],
        _fallback_registry: FallbackRegistry,
    ) -> AdapterExecutionResult:
        eid = str(execution_id)
        prior = sandbox.snapshot_for_execution(eid)
        backoff_ms = min(50, int(context.get("backoff_ms", 10)))
        await asyncio.sleep(backoff_ms / 1000.0)

        if context.get("simulate_retry_failure"):
            sandbox.retry_outcomes[eid] = {"success": False, "strategy": self.strategy_id}
            return AdapterExecutionResult(
                status="failed",
                reversible=False,
                prior_state=prior,
                outcome={"simulated_retry_success": False, "backoff_ms": backoff_ms},
                error_message="Simulated retry failed",
            )

        sandbox.retry_outcomes[eid] = {"success": True, "strategy": self.strategy_id}
        return AdapterExecutionResult(
            status="succeeded",
            reversible=False,
            prior_state=prior,
            outcome={"simulated_retry_success": True, "backoff_ms": backoff_ms},
        )

    async def rollback(
        self,
        _execution_id: uuid.UUID,
        _sandbox: SimulatorSandboxState,
        _prior_state: dict[str, Any],
    ) -> RollbackResult:
        return RollbackResult(
            rollback_status="unsupported",
            expected_restored_state={},
            actual_restored_state={},
            verified=False,
            message=f"Strategy '{self.strategy_id}' is non-reversible",
        )


class _SimulatedCooldownAdapter:
    """Applies a bounded cooldown in isolated SimulatorSandboxState (reversible)."""

    strategy_id = "apply_cooldown_and_reduce_rate"
    reversible = True

    def check_preconditions(
        self,
        _execution_id: uuid.UUID,
        _context: dict[str, Any],
        _fallback_registry: FallbackRegistry,
    ) -> tuple[bool, str | None]:
        return True, None

    async def execute(
        self,
        execution_id: uuid.UUID,
        sandbox: SimulatorSandboxState,
        context: dict[str, Any],
        _fallback_registry: FallbackRegistry,
    ) -> AdapterExecutionResult:
        eid = str(execution_id)
        prior = sandbox.snapshot_for_execution(eid)
        cooldown_s = min(60, max(1, int(context.get("cooldown_seconds", 10))))
        sandbox.cooldowns[eid] = {
            "cooldown_seconds": cooldown_s,
            "rate_factor": 0.5,
            "applied_at": datetime.now(UTC).isoformat(),
        }
        return AdapterExecutionResult(
            status="succeeded",
            reversible=True,
            prior_state=prior,
            outcome={"cooldown_seconds": cooldown_s, "rate_factor": 0.5},
        )

    async def rollback(
        self,
        execution_id: uuid.UUID,
        sandbox: SimulatorSandboxState,
        prior_state: dict[str, Any],
    ) -> RollbackResult:
        eid = str(execution_id)
        prev_cd = prior_state.get("cooldowns", {})
        if prev_cd:
            sandbox.cooldowns[eid] = dict(prev_cd)
        else:
            sandbox.cooldowns.pop(eid, None)
        actual = sandbox.snapshot_for_execution(eid).get("cooldowns", {})
        ok = actual == prev_cd
        return RollbackResult(
            rollback_status="rolled_back" if ok else "rollback_failed",
            expected_restored_state=prev_cd,
            actual_restored_state=actual,
            verified=ok,
            message="Cooldown restored in sandbox" if ok else "Cooldown restoration mismatch",
        )


class _SimulatedFallbackToolAdapter:
    """Switches to an explicitly registered alternative tool in sandbox (reversible)."""

    strategy_id = "switch_alternative_tool"
    reversible = True

    def check_preconditions(
        self,
        _execution_id: uuid.UUID,
        context: dict[str, Any],
        fallback_registry: FallbackRegistry,
    ) -> tuple[bool, str | None]:
        tool_name = str(context.get("affected_tool") or "")
        if not tool_name or tool_name not in fallback_registry.alternative_tools:
            return False, f"No registered fallback tool for '{tool_name or 'unknown'}'"
        return True, None

    async def execute(
        self,
        execution_id: uuid.UUID,
        sandbox: SimulatorSandboxState,
        context: dict[str, Any],
        fallback_registry: FallbackRegistry,
    ) -> AdapterExecutionResult:
        eid = str(execution_id)
        prior = sandbox.snapshot_for_execution(eid)
        tool_name = str(context["affected_tool"])
        alt_tool = fallback_registry.alternative_tools[tool_name]
        sandbox.fallback_selections.setdefault(eid, {})[tool_name] = alt_tool
        return AdapterExecutionResult(
            status="succeeded",
            reversible=True,
            prior_state=prior,
            outcome={"original_tool": tool_name, "selected_fallback": alt_tool},
        )

    async def rollback(
        self,
        execution_id: uuid.UUID,
        sandbox: SimulatorSandboxState,
        prior_state: dict[str, Any],
    ) -> RollbackResult:
        eid = str(execution_id)
        prev_fb = dict(prior_state.get("fallback_selections", {}))
        if prev_fb:
            sandbox.fallback_selections[eid] = prev_fb
        else:
            sandbox.fallback_selections.pop(eid, None)
        actual = sandbox.snapshot_for_execution(eid).get("fallback_selections", {})
        ok = actual == prev_fb
        return RollbackResult(
            rollback_status="rolled_back" if ok else "rollback_failed",
            expected_restored_state=prev_fb,
            actual_restored_state=actual,
            verified=ok,
            message="Fallback tool selection restored" if ok else "Fallback restoration mismatch",
        )


class _SimulatedToolSuspensionAdapter:
    """Temporarily suspends a failing tool in sandbox with expiration (reversible)."""

    strategy_id = "suspend_tool_and_inspect"
    reversible = True

    def check_preconditions(
        self,
        _execution_id: uuid.UUID,
        context: dict[str, Any],
        _fallback_registry: FallbackRegistry,
    ) -> tuple[bool, str | None]:
        if not context.get("affected_tool"):
            return False, "affected_tool is required for tool suspension"
        return True, None

    async def execute(
        self,
        execution_id: uuid.UUID,
        sandbox: SimulatorSandboxState,
        context: dict[str, Any],
        _fallback_registry: FallbackRegistry,
    ) -> AdapterExecutionResult:
        eid = str(execution_id)
        prior = sandbox.snapshot_for_execution(eid)
        tool_name = str(context["affected_tool"])
        until = datetime.now(UTC) + timedelta(minutes=15)
        sandbox.suspended_tools.setdefault(eid, {})[tool_name] = until
        return AdapterExecutionResult(
            status="succeeded",
            reversible=True,
            prior_state=prior,
            outcome={"suspended_tool": tool_name, "suspended_until": until.isoformat()},
        )

    async def rollback(
        self,
        execution_id: uuid.UUID,
        sandbox: SimulatorSandboxState,
        prior_state: dict[str, Any],
    ) -> RollbackResult:
        eid = str(execution_id)
        prev_susp = dict(prior_state.get("suspended_tools", {}))
        if prev_susp:
            sandbox.suspended_tools[eid] = {
                k: datetime.fromisoformat(v) for k, v in prev_susp.items()
            }
        else:
            sandbox.suspended_tools.pop(eid, None)
        actual = sandbox.snapshot_for_execution(eid).get("suspended_tools", {})
        ok = actual == prev_susp
        return RollbackResult(
            rollback_status="rolled_back" if ok else "rollback_failed",
            expected_restored_state=prev_susp,
            actual_restored_state=actual,
            verified=ok,
            message="Tool suspension lifted in sandbox" if ok else "Suspension rollback mismatch",
        )


class _ManualInvestigationAdapter:
    """Records a human investigation request without claiming remediation."""

    strategy_id = "manual_investigation"
    reversible = False

    def check_preconditions(
        self,
        _execution_id: uuid.UUID,
        _context: dict[str, Any],
        _fallback_registry: FallbackRegistry,
    ) -> tuple[bool, str | None]:
        return True, None

    async def execute(
        self,
        execution_id: uuid.UUID,
        sandbox: SimulatorSandboxState,
        context: dict[str, Any],
        _fallback_registry: FallbackRegistry,
    ) -> AdapterExecutionResult:
        eid = str(execution_id)
        prior = sandbox.snapshot_for_execution(eid)
        record = {
            "proposal_id": str(context.get("proposal_id")),
            "recorded_at": datetime.now(UTC).isoformat(),
            "note": "Manual investigation required; no automated remediation performed.",
        }
        sandbox.manual_investigations.setdefault(eid, []).append(record)
        return AdapterExecutionResult(
            status="requires_manual_intervention",
            reversible=False,
            prior_state=prior,
            outcome=record,
        )

    async def rollback(
        self,
        _execution_id: uuid.UUID,
        _sandbox: SimulatorSandboxState,
        _prior_state: dict[str, Any],
    ) -> RollbackResult:
        return RollbackResult(
            rollback_status="unsupported",
            expected_restored_state={},
            actual_restored_state={},
            verified=False,
            message="Manual investigation records are non-reversible",
        )


class RecoveryAdapterRegistry:
    """Explicit allowlist registry of sandboxed simulator recovery adapters."""

    _adapters: dict[str, RecoveryExecutionAdapter] = {
        "retry_bounded_backoff": _BoundedRetryAdapter("retry_bounded_backoff"),
        "retry_exponential_backoff": _BoundedRetryAdapter("retry_exponential_backoff"),
        "apply_cooldown_and_reduce_rate": _SimulatedCooldownAdapter(),
        "switch_alternative_tool": _SimulatedFallbackToolAdapter(),
        "suspend_tool_and_inspect": _SimulatedToolSuspensionAdapter(),
        "manual_investigation": _ManualInvestigationAdapter(),
    }

    @classmethod
    def get(cls, strategy_id: str) -> RecoveryExecutionAdapter | None:
        return cls._adapters.get(strategy_id)

    @classmethod
    def registered_strategies(cls) -> list[str]:
        return sorted(cls._adapters.keys())


class RecoveryVerificationService:
    """Verifies measurable post-execution sandbox outcomes independently of adapter return."""

    @staticmethod
    def verify(
        strategy_id: str,
        execution_id: uuid.UUID,
        sandbox: SimulatorSandboxState,
        adapter_result: AdapterExecutionResult,
        context: dict[str, Any],
    ) -> VerificationResult:
        now = datetime.now(UTC)
        eid = str(execution_id)

        if context.get("simulate_verification_inconclusive"):
            return VerificationResult(
                verification_status="inconclusive",
                verification_method="sandbox_state_inspection",
                expected_outcome="Measurable sandbox state change",
                actual_outcome="Verification probe returned inconclusive signal",
                supporting_evidence={},
                verified_at=now,
            )

        if strategy_id == "manual_investigation":
            return VerificationResult(
                verification_status="not_applicable",
                verification_method="manual_investigation_record",
                expected_outcome="Human investigation ticket logged",
                actual_outcome="Logged in sandbox manual_investigations",
                supporting_evidence={"count": len(sandbox.manual_investigations.get(eid, []))},
                verified_at=now,
            )

        if adapter_result.status != "succeeded":
            return VerificationResult(
                verification_status="verified_failure",
                verification_method="adapter_status_check",
                expected_outcome="Simulated operation succeeds",
                actual_outcome=adapter_result.error_message or adapter_result.status,
                supporting_evidence=adapter_result.outcome,
                verified_at=now,
            )

        if strategy_id in ("retry_bounded_backoff", "retry_exponential_backoff"):
            ok = bool(sandbox.retry_outcomes.get(eid, {}).get("success"))
            return VerificationResult(
                verification_status="verified_success" if ok else "verified_failure",
                verification_method="sandbox_retry_outcome",
                expected_outcome="Simulated retry outcome success=True",
                actual_outcome=f"success={ok}",
                supporting_evidence=sandbox.retry_outcomes.get(eid, {}),
                verified_at=now,
            )

        if strategy_id == "apply_cooldown_and_reduce_rate":
            cd = sandbox.cooldowns.get(eid, {})
            ok = cd.get("cooldown_seconds", 0) > 0
            return VerificationResult(
                verification_status="verified_success" if ok else "verified_failure",
                verification_method="sandbox_cooldown_check",
                expected_outcome="Active cooldown_seconds > 0 in sandbox",
                actual_outcome=f"cooldown_seconds={cd.get('cooldown_seconds')}",
                supporting_evidence=cd,
                verified_at=now,
            )

        if strategy_id == "switch_alternative_tool":
            fb = sandbox.fallback_selections.get(eid, {})
            tool_name = str(context.get("affected_tool") or "")
            ok = tool_name in fb
            return VerificationResult(
                verification_status="verified_success" if ok else "verified_failure",
                verification_method="sandbox_fallback_selection_check",
                expected_outcome=f"Fallback registered for {tool_name}",
                actual_outcome=f"selected={fb.get(tool_name)}",
                supporting_evidence=fb,
                verified_at=now,
            )

        if strategy_id == "suspend_tool_and_inspect":
            susp = sandbox.suspended_tools.get(eid, {})
            tool_name = str(context.get("affected_tool") or "")
            ok = tool_name in susp
            return VerificationResult(
                verification_status="verified_success" if ok else "verified_failure",
                verification_method="sandbox_tool_suspension_check",
                expected_outcome=f"Tool {tool_name} suspended in sandbox",
                actual_outcome=f"suspended={ok}",
                supporting_evidence={k: v.isoformat() for k, v in susp.items()},
                verified_at=now,
            )

        return VerificationResult(
            verification_status="inconclusive",
            verification_method="fallback_check",
            expected_outcome="Known strategy verification",
            actual_outcome="Unknown strategy",
            supporting_evidence={},
            verified_at=now,
        )

