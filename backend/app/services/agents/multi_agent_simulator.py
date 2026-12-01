"""Multi-Agent Synthetic Execution Simulator.

Generates realistic, reproducible execution traces, steps, and tool calls across
5 agent archetypes, 7 simulated tools, and 15 workload scenarios using isolated
random generators (never mutating global random state).
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

from app.services.agents.simulator import SimulatedStep, SimulatedToolCall
from app.services.agents.workload_profiles import (
    ARCHETYPE_PROFILES,
    TOOL_PROFILES,
    ArchetypeType,
    ExpandedScenarioType,
    ToolNameType,
    WorkloadRegimeType,
)
from app.services.agents.workload_scheduler import ScheduledExecutionSpec


@dataclass
class MultiAgentSimulatedExecution:
    """Complete multi-agent simulated execution compatible with TelemetryGenerator."""

    execution_id: uuid.UUID
    agent_id: uuid.UUID
    agent_key: str
    archetype: ArchetypeType
    task_id: str
    task_description: str
    scenario: ExpandedScenarioType
    regime: WorkloadRegimeType
    status: Literal["pending", "running", "succeeded", "failed", "cancelled", "timeout"]
    started_at: datetime
    completed_at: datetime | None
    duration_ms: int
    error_message: str | None
    outcome: dict[str, Any] | None
    steps: list[SimulatedStep] = field(default_factory=list)
    total_tokens: int = 0
    dataset_run_id: str | None = None

    @property
    def all_tool_calls(self) -> list[SimulatedToolCall]:
        """Aggregate list of all tool calls across all steps."""
        calls: list[SimulatedToolCall] = []
        for step in self.steps:
            calls.extend(step.tool_calls)
        return calls


def _deterministic_uuid(rng: random.Random) -> uuid.UUID:
    """Generate a deterministic UUID4-shaped identifier from an isolated RNG."""
    return uuid.UUID(int=rng.getrandbits(128), version=4)


def _sample_log_normal(rng: random.Random, mean_ms: float, sigma: float) -> int:
    """Sample a positive integer millisecond latency from a log-normal distribution."""
    mu = math.log(max(mean_ms, 10.0)) - (sigma**2 / 2.0)
    return max(10, int(round(rng.lognormvariate(mu, sigma))))


def compute_logical_digest(sim: MultiAgentSimulatedExecution) -> str:
    """Compute a deterministic SHA-256 digest of logical execution fields.

    Excludes wall-clock ingestion timestamps; includes deterministic execution
    structure, timestamps, steps, tool calls, and status.
    """
    canonical = {
        "agent_key": sim.agent_key,
        "archetype": sim.archetype,
        "scenario": sim.scenario,
        "regime": sim.regime,
        "status": sim.status,
        "started_at": sim.started_at.isoformat(),
        "completed_at": sim.completed_at.isoformat() if sim.completed_at else None,
        "duration_ms": sim.duration_ms,
        "total_tokens": sim.total_tokens,
        "steps": [
            {
                "step_number": s.step_number,
                "step_type": s.step_type,
                "latency_ms": s.latency_ms,
                "success": s.success,
                "tool_calls": [
                    {
                        "tool_name": tc.tool_name,
                        "latency_ms": tc.latency_ms,
                        "success": tc.success,
                        "attempt": tc.attempt,
                    }
                    for tc in s.tool_calls
                ],
            }
            for s in sim.steps
        ],
    }
    encoded = json.dumps(canonical, sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class MultiAgentSimulator:
    """Deterministic simulator supporting 5 agent archetypes, 7 tools, and 15 scenarios."""

    def simulate_from_spec(
        self,
        spec: ScheduledExecutionSpec,
        agent_id: uuid.UUID,
        dataset_run_id: str | None = None,
    ) -> MultiAgentSimulatedExecution:
        """Simulate a complete execution trace from a ScheduledExecutionSpec.

        Args:
            spec: Scheduled execution metadata and isolated execution_seed.
            agent_id: Registered UUID of the synthetic agent.
            dataset_run_id: Synthetic run identifier for audit metadata.

        Returns:
            MultiAgentSimulatedExecution with chronologically consistent steps & tool calls.
        """
        rng_seed: int | str = (
            f"{dataset_run_id}:{spec.execution_seed}"
            if dataset_run_id is not None
            else spec.execution_seed
        )
        rng = random.Random(rng_seed)
        profile = ARCHETYPE_PROFILES[spec.archetype]
        exec_uuid = _deterministic_uuid(rng)
        task_id = f"task-{exec_uuid.hex[:8]}"
        task_description = f"Execute {spec.archetype} workflow for {task_id}"

        steps: list[SimulatedStep] = []
        t = spec.started_at
        lat_mult = spec.regime_modifiers.latency_multiplier * (
            1.0 + min(0.8, spec.concurrency_hint * 0.05)
        )

        target_steps = rng.randint(profile.min_steps, profile.max_steps)
        if spec.scenario == "agent_reasoning_loop":
            target_steps = max(target_steps, profile.max_steps + rng.randint(2, 4))
        elif spec.force_non_eligible_status in ("cancelled", "running"):
            target_steps = max(2, target_steps // 2)
        elif spec.scenario in (
            "tool_timeout",
            "rate_limit",
            "repeated_tool_failures",
            "cascading_dependency_failure",
            "recovery_failure",
            "partial_failure",
            "resource_pressure",
        ):
            target_steps = max(target_steps, 4)

        failure_step = self._choose_failure_step(rng, spec.scenario, target_steps)

        final_status: Literal["pending", "running", "succeeded", "failed", "cancelled", "timeout"] = (
            "succeeded"
        )
        error_message: str | None = None
        total_tokens = 0

        for step_idx in range(1, target_steps + 1):
            step_type = self._pick_step_type(profile.step_sequence, step_idx, target_steps)
            step_lat, step_ok, step_err, step_calls, step_tokens = self._simulate_step(
                rng=rng,
                spec=spec,
                step_idx=step_idx,
                failure_step=failure_step,
                step_type=step_type,
                step_start=t,
                lat_mult=lat_mult,
                preferred_tools=profile.preferred_tools,
                avg_tokens=profile.avg_tokens_per_llm_step,
                mean_overhead=profile.mean_step_overhead_ms,
            )

            total_tokens += step_tokens.get("total_tokens", 0)
            steps.append(
                SimulatedStep(
                    step_id=_deterministic_uuid(rng),
                    step_number=step_idx,
                    step_type=step_type,
                    input={"step": step_idx, "type": step_type},
                    output={"ok": step_ok} if step_ok else None,
                    latency_ms=step_lat,
                    started_at=t,
                    success=step_ok,
                    error_message=step_err,
                    tool_calls=step_calls,
                    tokens_used=step_tokens,
                )
            )
            t += timedelta(milliseconds=step_lat)

            # Determine if execution terminates early on failure/timeout
            if not step_ok and self._is_terminal_step_failure(
                spec.scenario, step_idx, failure_step
            ):
                if spec.scenario == "tool_timeout" or (
                    spec.scenario in ("high_concurrency_workload", "resource_pressure", "agent_reasoning_loop")
                    and "timeout" in (step_err or "").lower()
                ):
                    final_status = "timeout"
                else:
                    final_status = "failed"
                error_message = step_err
                break

        # Post-loop outcome resolution for loop/concurrency/non-eligible scenarios
        if spec.force_non_eligible_status == "cancelled":
            final_status = "cancelled"
            error_message = "Execution cancelled by caller"
        elif spec.force_non_eligible_status == "running":
            final_status = "running"
            error_message = None
        elif final_status == "succeeded" and spec.scenario == "agent_reasoning_loop":
            final_status = "timeout" if rng.random() < 0.5 else "failed"
            error_message = "Agent exceeded maximum reasoning loop step budget"
        elif final_status == "succeeded" and spec.scenario == "partial_failure":
            final_status = "failed"
            error_message = "Final validation step failed on partial output"
        elif final_status == "succeeded" and spec.scenario == "high_concurrency_workload":
            fail_prob = min(0.60, 0.20 + spec.concurrency_hint * 0.04)
            if rng.random() < fail_prob:
                final_status = "timeout"
                error_message = "Execution timed out due to concurrent resource contention"

        duration_ms = sum(s.latency_ms for s in steps)
        completed_at: datetime | None = (
            None
            if final_status == "running"
            else spec.started_at + timedelta(milliseconds=duration_ms)
        )

        # Outcome JSONB is post-completion metadata (never in FEATURE_COLUMNS)
        outcome = (
            None
            if final_status == "running"
            else {
                "scenario": spec.scenario,
                "regime": spec.regime,
                "archetype": spec.archetype,
                "dataset_run_id": dataset_run_id,
                "synthetic": True,
            }
        )

        return MultiAgentSimulatedExecution(
            execution_id=exec_uuid,
            agent_id=agent_id,
            agent_key=spec.agent_key,
            archetype=spec.archetype,
            task_id=task_id,
            task_description=task_description,
            scenario=spec.scenario,
            regime=spec.regime,
            status=final_status,
            started_at=spec.started_at,
            completed_at=completed_at,
            duration_ms=duration_ms,
            error_message=error_message,
            outcome=outcome,
            steps=steps,
            total_tokens=total_tokens,
            dataset_run_id=dataset_run_id,
        )

    @staticmethod
    def _pick_step_type(sequence: tuple[str, ...], step_idx: int, total_steps: int) -> str:
        """Select a valid step_type for the current step index."""
        if step_idx == 1:
            return "plan"
        if step_idx == total_steps:
            return "finalize"
        middle = sequence[1:-1] if len(sequence) > 2 else ("tool_call",)
        return middle[(step_idx - 2) % len(middle)]

    @staticmethod
    def _choose_failure_step(
        rng: random.Random,
        scenario: ExpandedScenarioType,
        total_steps: int,
    ) -> int:
        """Select deterministic step index where a failure scenario turns terminal."""
        if scenario in ("api_failure", "invalid_tool_response"):
            # ~25% immediate step-2 failures, ~75% downstream step 3+ failures
            if total_steps <= 2 or rng.random() < 0.25:
                return 2
            return rng.randint(3, max(3, total_steps - 1))
        if scenario == "partial_failure":
            return max(3, int(total_steps * 0.65))
        if scenario in (
            "tool_timeout",
            "rate_limit",
            "repeated_tool_failures",
            "cascading_dependency_failure",
            "recovery_failure",
            "resource_pressure",
        ):
            upper = max(3, total_steps - 1)
            return rng.randint(3, upper)
        return total_steps

    @staticmethod
    def _is_terminal_step_failure(
        scenario: ExpandedScenarioType,
        step_idx: int,
        failure_step: int,
    ) -> bool:
        """Return True if a step failure should terminate the execution."""
        if scenario in ("recovery_after_transient_failure", "near_miss_degradation"):
            return False
        return step_idx >= failure_step

    def _simulate_step(
        self,
        rng: random.Random,
        spec: ScheduledExecutionSpec,
        step_idx: int,
        failure_step: int,
        step_type: str,
        step_start: datetime,
        lat_mult: float,
        preferred_tools: tuple[ToolNameType, ...],
        avg_tokens: int,
        mean_overhead: float,
    ) -> tuple[int, bool, str | None, list[SimulatedToolCall], dict[str, int]]:
        """Simulate one execution step and its tool calls."""
        scenario = spec.scenario
        calls: list[SimulatedToolCall] = []
        tokens: dict[str, int] = {}

        if step_type in ("plan", "generate", "reflect", "finalize"):
            prompt_t = max(50, int(avg_tokens * rng.uniform(0.55, 0.85)))
            comp_t = max(25, int(avg_tokens * rng.uniform(0.25, 0.55)))
            if scenario == "resource_pressure":
                prompt_t = int(prompt_t * (1.5 + 0.6 * step_idx))
            tokens = {
                "prompt_tokens": prompt_t,
                "completion_tokens": comp_t,
                "total_tokens": prompt_t + comp_t,
            }

        overhead_ms = _sample_log_normal(rng, mean_overhead * lat_mult, 0.35)
        if scenario == "slow_success":
            overhead_ms = int(overhead_ms * rng.uniform(2.0, 3.2))
        elif scenario == "near_miss_degradation":
            overhead_ms = int(overhead_ms * rng.uniform(2.2, 3.6))
        elif scenario == "resource_pressure":
            overhead_ms = int(overhead_ms * (1.2 + 0.4 * step_idx))

        step_ok = True
        step_err: str | None = None
        tc_elapsed = 0

        if step_type in ("retrieve", "tool_call", "aggregate"):
            tool_name = self._choose_tool(rng, scenario, spec.regime_modifiers.affected_tool, preferred_tools)
            tool_prof = TOOL_PROFILES[tool_name]
            attempts = self._determine_attempts(rng, scenario, step_idx, failure_step)
            call_t = step_start

            for attempt in range(1, attempts + 1):
                tc_lat, tc_ok, tc_err = self._simulate_tool_outcome(
                    rng=rng,
                    scenario=scenario,
                    tool_prof=tool_prof,
                    lat_mult=lat_mult,
                    attempt=attempt,
                    attempts=attempts,
                    step_idx=step_idx,
                    failure_step=failure_step,
                )
                calls.append(
                    SimulatedToolCall(
                        tool_call_id=_deterministic_uuid(rng),
                        tool_name=tool_name,
                        arguments={"attempt": attempt, "step": step_idx},
                        response={"status": "ok"} if tc_ok else None,
                        latency_ms=tc_lat,
                        success=tc_ok,
                        error_message=tc_err,
                        called_at=call_t,
                        attempt=attempt,
                    )
                )
                tc_elapsed += tc_lat
                call_t += timedelta(milliseconds=tc_lat)
                if not tc_ok:
                    step_ok = False
                    step_err = tc_err
                else:
                    step_ok = True
                    step_err = None
                    break

        elif step_idx >= failure_step and scenario in (
            "invalid_tool_response",
            "partial_failure",
            "resource_pressure",
            "tool_timeout",
            "api_failure",
            "rate_limit",
            "repeated_tool_failures",
            "cascading_dependency_failure",
            "recovery_failure",
        ):
            step_ok = False
            if scenario == "tool_timeout":
                step_err = "Execution step timeout exceeded deadline"
            elif scenario == "resource_pressure":
                step_err = "ResourceExhaustion: memory and context budget exceeded"
            else:
                step_err = f"ValidationError: step {step_idx} failed under {scenario}"

        total_step_lat = max(10, overhead_ms + tc_elapsed)
        return total_step_lat, step_ok, step_err, calls, tokens

    @staticmethod
    def _choose_tool(
        rng: random.Random,
        scenario: ExpandedScenarioType,
        affected_tool: ToolNameType | None,
        preferred_tools: tuple[ToolNameType, ...],
    ) -> ToolNameType:
        if scenario == "cascading_dependency_failure":
            return "external_service"
        if scenario == "rate_limit":
            return rng.choice(("http_api", "search_web"))
        if scenario == "resource_pressure":
            return rng.choice(("file_processor", "vector_retrieve"))
        if affected_tool and rng.random() < 0.45:
            return affected_tool
        return rng.choice(preferred_tools)

    @staticmethod
    def _determine_attempts(
        rng: random.Random,
        scenario: ExpandedScenarioType,
        step_idx: int,
        failure_step: int,
    ) -> int:
        if scenario in ("tool_timeout", "repeated_tool_failures", "rate_limit"):
            if step_idx >= failure_step:
                return rng.randint(2, 4)
            return 2 if step_idx == 2 else 1
        if scenario in (
            "recovery_after_transient_failure",
            "recovery_failure",
            "near_miss_degradation",
            "cascading_dependency_failure",
        ):
            return 2 if step_idx == 2 or step_idx >= failure_step else 1
        if scenario == "partial_failure" and step_idx >= failure_step:
            return 2
        return 1

    @staticmethod
    def _simulate_tool_outcome(
        rng: random.Random,
        scenario: ExpandedScenarioType,
        tool_prof: Any,
        lat_mult: float,
        attempt: int,
        attempts: int,
        step_idx: int,
        failure_step: int,
    ) -> tuple[int, bool, str | None]:
        base_lat = _sample_log_normal(rng, tool_prof.mean_latency_ms * lat_mult, tool_prof.sigma)

        # Pre-failure progressive degradation at step 2 (early-warning signal, recovers once)
        if step_idx < failure_step and step_idx == 2 and scenario in (
            "tool_timeout",
            "rate_limit",
            "repeated_tool_failures",
            "cascading_dependency_failure",
            "recovery_failure",
        ):
            if attempt < attempts:
                return int(base_lat * 2.1), False, f"Transient degradation on {tool_prof.name}"
            return int(base_lat * 1.9), True, None

        if scenario == "tool_timeout" and step_idx >= failure_step:
            timeout_lat = int(tool_prof.timeout_ms * (1.1 + 0.35 * attempt))
            return timeout_lat, False, f"Tool timeout after {timeout_lat} ms"
        if scenario == "api_failure" and step_idx >= failure_step:
            return base_lat, False, "HTTP 503 Service Unavailable from upstream API"
        if scenario == "rate_limit" and step_idx >= failure_step:
            return base_lat + 250, False, "RateLimitError: HTTP 429 Too Many Requests"
        if scenario == "repeated_tool_failures" and step_idx >= failure_step:
            return base_lat, False, f"Repeated failure on {tool_prof.name} (attempt {attempt})"
        if scenario == "cascading_dependency_failure" and step_idx >= failure_step:
            return base_lat * 2, False, "Cascading dependency failure: external_service unreachable"
        if scenario == "invalid_tool_response" and step_idx >= failure_step:
            return base_lat, False, "JSONDecodeError: malformed response from tool"
        if scenario == "partial_failure" and step_idx >= failure_step:
            return base_lat, False, "Partial step failure during downstream aggregation"
        if scenario == "recovery_after_transient_failure" and step_idx == 2:
            if attempt < attempts:
                return base_lat * 2, False, "Transient timeout recovered on retry"
            return base_lat, True, None
        if scenario == "recovery_failure" and step_idx >= failure_step:
            return base_lat * 2, False, "Recovery attempt failed after transient error"
        if scenario == "near_miss_degradation":
            if step_idx == 2 and attempt < attempts:
                return int(tool_prof.timeout_ms * 0.85), False, "Transient warning latency spike"
            return int(base_lat * 2.4), True, None
        if scenario == "slow_success":
            return int(base_lat * 2.2), True, None

        return base_lat, True, None

