"""Agent Execution Simulator.

Generates realistic synthetic AI agent execution traces, step latencies,
tool invocations, token metrics, and correlated failure scenarios.
Complies with AGENTS.md, ARCHITECTURE.md, and DATABASE_SCHEMA.md.
"""

from __future__ import annotations

import math
import random
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from app.schemas.execution_schemas import SimulationScenarioType

DEFAULT_SIMULATOR_AGENT_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")


@dataclass
class SimulatedToolCall:
    """Represents a simulated atomic tool call within an execution step."""

    tool_call_id: uuid.UUID
    tool_name: str
    arguments: dict[str, Any]
    response: dict[str, Any] | None
    latency_ms: int
    success: bool
    error_message: str | None
    called_at: datetime
    attempt: int = 1


@dataclass
class SimulatedStep:
    """Represents a single step in a simulated agent execution."""

    step_id: uuid.UUID
    step_number: int
    step_type: str
    input: dict[str, Any]
    output: dict[str, Any] | None
    latency_ms: int
    started_at: datetime
    success: bool
    error_message: str | None
    tool_calls: list[SimulatedToolCall] = field(default_factory=list)
    tokens_used: dict[str, int] = field(default_factory=dict)


@dataclass
class SimulatedExecution:
    """Complete simulated execution containing execution metadata, steps, and tool calls."""

    execution_id: uuid.UUID
    agent_id: uuid.UUID
    task_id: str
    task_description: str
    scenario: SimulationScenarioType
    status: Literal["pending", "running", "succeeded", "failed", "cancelled", "timeout"]
    started_at: datetime
    completed_at: datetime
    duration_ms: int
    error_message: str | None
    outcome: dict[str, Any] | None
    steps: list[SimulatedStep]
    total_tokens: int

    @property
    def all_tool_calls(self) -> list[SimulatedToolCall]:
        """Aggregate list of all tool calls across all steps."""
        tool_calls: list[SimulatedToolCall] = []
        for step in self.steps:
            tool_calls.extend(step.tool_calls)
        return tool_calls


class AgentExecutionSimulator:
    """Configurable synthetic agent execution generator.

    Models realistic step transitions, log-normal step and tool latencies,
    token consumption, and correlated multi-step failure modes.
    """

    def __init__(self, seed: int | None = None) -> None:
        """Initialize the simulator with an optional deterministic seed.

        Args:
            seed: Optional integer seed for reproducible random generation.
        """
        self._rng = random.Random(seed)

    def _sample_log_normal_latency(self, mean_ms: float, sigma: float = 0.35) -> int:
        """Sample latency in milliseconds from a log-normal distribution.

        Args:
            mean_ms: Target mean latency in milliseconds.
            sigma: Standard deviation parameter of the underlying normal distribution.

        Returns:
            Sampled latency rounded to an integer >= 10 ms.
        """
        # For lognormal distribution: mean = exp(mu + sigma^2 / 2) => mu = ln(mean) - sigma^2 / 2
        mu = math.log(max(mean_ms, 10.0)) - (sigma**2 / 2.0)
        sampled = self._rng.lognormvariate(mu, sigma)
        return max(10, int(round(sampled)))

    def simulate(
        self,
        scenario: SimulationScenarioType = "success",
        agent_id: uuid.UUID | None = None,
        task_id: str | None = None,
        task_description: str | None = None,
        base_time: datetime | None = None,
    ) -> SimulatedExecution:
        """Simulate a complete agent execution under the specified scenario.

        Args:
            scenario: Failure mode or execution profile to simulate.
            agent_id: Optional agent UUID. Defaults to DEFAULT_SIMULATOR_AGENT_ID.
            task_id: Optional task identifier. Auto-generated if omitted.
            task_description: Optional description of the task.
            base_time: Optional starting timestamp (defaults to current UTC time).

        Returns:
            SimulatedExecution data container with all steps and tool calls.
        """
        resolved_agent_id = agent_id or DEFAULT_SIMULATOR_AGENT_ID
        exec_uuid = uuid.uuid4()
        resolved_task_id = task_id or f"task-sim-{exec_uuid.hex[:8]}"
        resolved_description = (
            task_description
            or f"Synthesize market research and analyze performance metrics for query {resolved_task_id}"
        )
        current_time = base_time or datetime.now(UTC)
        exec_started_at = current_time

        builder = {
            "success": self._simulate_success,
            "tool_timeout": self._simulate_tool_timeout,
            "api_failure": self._simulate_api_failure,
            "rate_limit": self._simulate_rate_limit,
            "high_latency": self._simulate_high_latency,
            "repeated_tool_failures": self._simulate_repeated_tool_failures,
            "partial_failure": self._simulate_partial_failure,
        }.get(scenario, self._simulate_success)

        steps, final_status, error_message, outcome = builder(
            _exec_uuid=exec_uuid,
            start_time=current_time,
            task_description=resolved_description,
        )

        total_duration_ms = sum(s.latency_ms for s in steps)
        completed_at = exec_started_at + timedelta(milliseconds=total_duration_ms)
        total_tokens = sum(s.tokens_used.get("total_tokens", 0) for s in steps)

        return SimulatedExecution(
            execution_id=exec_uuid,
            agent_id=resolved_agent_id,
            task_id=resolved_task_id,
            task_description=resolved_description,
            scenario=scenario,
            status=final_status,
            started_at=exec_started_at,
            completed_at=completed_at,
            duration_ms=total_duration_ms,
            error_message=error_message,
            outcome=outcome,
            steps=steps,
            total_tokens=total_tokens,
        )

    def _simulate_success(
        self,
        _exec_uuid: uuid.UUID,
        start_time: datetime,
        task_description: str,
    ) -> tuple[
        list[SimulatedStep],
        Literal["succeeded", "failed", "timeout"],
        str | None,
        dict[str, Any] | None,
    ]:
        """Normal execution: plan -> retrieve (search) -> tool_call (db) -> generate -> finalize."""
        steps: list[SimulatedStep] = []
        t = start_time

        # Step 1: Plan
        step1_lat = self._sample_log_normal_latency(280.0)
        tokens1 = {"prompt_tokens": 180, "completion_tokens": 85, "total_tokens": 265}
        steps.append(
            SimulatedStep(
                step_id=uuid.uuid4(),
                step_number=1,
                step_type="plan",
                input={"task": task_description},
                output={"plan": ["retrieve market data", "query internal metrics", "generate report", "validate"]},
                latency_ms=step1_lat,
                started_at=t,
                success=True,
                error_message=None,
                tokens_used=tokens1,
            )
        )
        t += timedelta(milliseconds=step1_lat)

        # Step 2: Retrieve with web search tool
        step2_tc_lat = self._sample_log_normal_latency(320.0)
        step2_lat = step2_tc_lat + self._sample_log_normal_latency(80.0)
        tc1 = SimulatedToolCall(
            tool_call_id=uuid.uuid4(),
            tool_name="search_web",
            arguments={"query": "agentic AI reliability benchmarks 2026"},
            response={"results_count": 5, "top_result": "Reliability in Autonomous LLM Systems: SRE Patterns"},
            latency_ms=step2_tc_lat,
            success=True,
            error_message=None,
            called_at=t,
            attempt=1,
        )
        steps.append(
            SimulatedStep(
                step_id=uuid.uuid4(),
                step_number=2,
                step_type="retrieve",
                input={"query": "agentic AI reliability benchmarks 2026"},
                output={"documents_found": 5},
                latency_ms=step2_lat,
                started_at=t,
                success=True,
                error_message=None,
                tool_calls=[tc1],
            )
        )
        t += timedelta(milliseconds=step2_lat)

        # Step 3: Tool call with DB query
        step3_tc_lat = self._sample_log_normal_latency(190.0)
        step3_lat = step3_tc_lat + self._sample_log_normal_latency(60.0)
        tc2 = SimulatedToolCall(
            tool_call_id=uuid.uuid4(),
            tool_name="query_db",
            arguments={"table": "agent_performance_metrics", "limit": 20},
            response={"rows_returned": 20, "status": "ok"},
            latency_ms=step3_tc_lat,
            success=True,
            error_message=None,
            called_at=t,
            attempt=1,
        )
        steps.append(
            SimulatedStep(
                step_id=uuid.uuid4(),
                step_number=3,
                step_type="tool_call",
                input={"action": "query_db", "table": "agent_performance_metrics"},
                output={"rows_returned": 20},
                latency_ms=step3_lat,
                started_at=t,
                success=True,
                error_message=None,
                tool_calls=[tc2],
            )
        )
        t += timedelta(milliseconds=step3_lat)

        # Step 4: Generate
        step4_lat = self._sample_log_normal_latency(650.0)
        tokens4 = {"prompt_tokens": 620, "completion_tokens": 240, "total_tokens": 860}
        steps.append(
            SimulatedStep(
                step_id=uuid.uuid4(),
                step_number=4,
                step_type="generate",
                input={"context_length": 860},
                output={"draft_text": "Analysis shows overall agent availability is 99.4% with median latency 420ms."},
                latency_ms=step4_lat,
                started_at=t,
                success=True,
                error_message=None,
                tokens_used=tokens4,
            )
        )
        t += timedelta(milliseconds=step4_lat)

        # Step 5: Finalize
        step5_lat = self._sample_log_normal_latency(110.0)
        steps.append(
            SimulatedStep(
                step_id=uuid.uuid4(),
                step_number=5,
                step_type="finalize",
                input={"action": "package_response"},
                output={"status": "completed", "summary": "Analysis completed successfully"},
                latency_ms=step5_lat,
                started_at=t,
                success=True,
                error_message=None,
            )
        )

        outcome = {"status": "success", "result": "Report generated with 2 evidence sources"}
        return steps, "succeeded", None, outcome

    def _simulate_tool_timeout(
        self,
        _exec_uuid: uuid.UUID,
        start_time: datetime,
        task_description: str,
    ) -> tuple[
        list[SimulatedStep],
        Literal["succeeded", "failed", "timeout"],
        str | None,
        dict[str, Any] | None,
    ]:
        """Tool timeout: plan -> retrieve (vector_search) -> tool_call hangs and exceeds timeout."""
        steps: list[SimulatedStep] = []
        t = start_time

        # Step 1: Plan
        step1_lat = self._sample_log_normal_latency(240.0)
        steps.append(
            SimulatedStep(
                step_id=uuid.uuid4(),
                step_number=1,
                step_type="plan",
                input={"task": task_description},
                output={"plan": ["query warehouse database", "generate summary"]},
                latency_ms=step1_lat,
                started_at=t,
                success=True,
                error_message=None,
                tokens_used={"prompt_tokens": 150, "completion_tokens": 60, "total_tokens": 210},
            )
        )
        t += timedelta(milliseconds=step1_lat)

        # Step 2: Tool call that times out (15,200 ms)
        timeout_ms = 15200 + self._rng.randint(50, 500)
        timeout_err = f"ToolExecutionTimeout: tool 'query_db' exceeded maximum timeout deadline of 10000ms (elapsed {timeout_ms}ms)"
        tc = SimulatedToolCall(
            tool_call_id=uuid.uuid4(),
            tool_name="query_db",
            arguments={"query": "SELECT * FROM large_telemetry_partition WHERE execution_id IS NOT NULL"},
            response=None,
            latency_ms=timeout_ms,
            success=False,
            error_message=timeout_err,
            called_at=t,
            attempt=1,
        )
        steps.append(
            SimulatedStep(
                step_id=uuid.uuid4(),
                step_number=2,
                step_type="tool_call",
                input={"tool": "query_db"},
                output=None,
                latency_ms=timeout_ms + 40,
                started_at=t,
                success=False,
                error_message=timeout_err,
                tool_calls=[tc],
            )
        )

        exec_err = f"Execution timed out during step 2: {timeout_err}"
        return steps, "timeout", exec_err, None

    def _simulate_api_failure(
        self,
        _exec_uuid: uuid.UUID,
        start_time: datetime,
        task_description: str,
    ) -> tuple[
        list[SimulatedStep],
        Literal["succeeded", "failed", "timeout"],
        str | None,
        dict[str, Any] | None,
    ]:
        """API failure: plan succeeds, retrieve hits HTTP 503 from external upstream service."""
        steps: list[SimulatedStep] = []
        t = start_time

        # Step 1: Plan
        step1_lat = self._sample_log_normal_latency(230.0)
        steps.append(
            SimulatedStep(
                step_id=uuid.uuid4(),
                step_number=1,
                step_type="plan",
                input={"task": task_description},
                output={"plan": ["query search API", "synthesize findings"]},
                latency_ms=step1_lat,
                started_at=t,
                success=True,
                error_message=None,
                tokens_used={"prompt_tokens": 160, "completion_tokens": 70, "total_tokens": 230},
            )
        )
        t += timedelta(milliseconds=step1_lat)

        # Step 2: Retrieve fails with 503
        tc_lat = self._sample_log_normal_latency(450.0)
        api_err = "UpstreamServiceUnavailable: search service returned HTTP 503 Service Unavailable (Backend unreachable)"
        tc = SimulatedToolCall(
            tool_call_id=uuid.uuid4(),
            tool_name="search_web",
            arguments={"query": "agent reliability benchmarks"},
            response={"status_code": 503, "body": "Service Unavailable"},
            latency_ms=tc_lat,
            success=False,
            error_message=api_err,
            called_at=t,
            attempt=1,
        )
        steps.append(
            SimulatedStep(
                step_id=uuid.uuid4(),
                step_number=2,
                step_type="retrieve",
                input={"query": "agent reliability benchmarks"},
                output=None,
                latency_ms=tc_lat + 50,
                started_at=t,
                success=False,
                error_message=api_err,
                tool_calls=[tc],
            )
        )

        exec_err = f"Execution aborted at step 2: {api_err}"
        return steps, "failed", exec_err, None

    def _simulate_rate_limit(
        self,
        _exec_uuid: uuid.UUID,
        start_time: datetime,
        task_description: str,
    ) -> tuple[
        list[SimulatedStep],
        Literal["succeeded", "failed", "timeout"],
        str | None,
        dict[str, Any] | None,
    ]:
        """Rate limit hit: plan succeeds, generate step gets throttled by model provider with HTTP 429."""
        steps: list[SimulatedStep] = []
        t = start_time

        # Step 1: Plan
        step1_lat = self._sample_log_normal_latency(250.0)
        steps.append(
            SimulatedStep(
                step_id=uuid.uuid4(),
                step_number=1,
                step_type="plan",
                input={"task": task_description},
                output={"plan": ["generate response"]},
                latency_ms=step1_lat,
                started_at=t,
                success=True,
                error_message=None,
                tokens_used={"prompt_tokens": 140, "completion_tokens": 60, "total_tokens": 200},
            )
        )
        t += timedelta(milliseconds=step1_lat)

        # Step 2: Generate hits 429 rate limit
        rate_err = "RateLimitExceeded: HTTP 429 Too Many Requests - Token per minute quota exceeded (retry-after: 60s)"
        step2_lat = 180 + self._rng.randint(10, 50)
        steps.append(
            SimulatedStep(
                step_id=uuid.uuid4(),
                step_number=2,
                step_type="generate",
                input={"prompt_tokens": 850},
                output=None,
                latency_ms=step2_lat,
                started_at=t,
                success=False,
                error_message=rate_err,
            )
        )

        exec_err = f"Execution aborted at step 2: {rate_err}"
        return steps, "failed", exec_err, None

    def _simulate_high_latency(
        self,
        _exec_uuid: uuid.UUID,
        start_time: datetime,
        task_description: str,
    ) -> tuple[
        list[SimulatedStep],
        Literal["succeeded", "failed", "timeout"],
        str | None,
        dict[str, Any] | None,
    ]:
        """High latency scenario: All steps succeed, but experience severe latency degradation > 4000ms."""
        steps: list[SimulatedStep] = []
        t = start_time

        # Step 1: Plan with latency spike
        step1_lat = self._sample_log_normal_latency(4500.0, sigma=0.2)
        tokens1 = {"prompt_tokens": 210, "completion_tokens": 90, "total_tokens": 300}
        steps.append(
            SimulatedStep(
                step_id=uuid.uuid4(),
                step_number=1,
                step_type="plan",
                input={"task": task_description},
                output={"plan": ["retrieve documents", "synthesize summary"]},
                latency_ms=step1_lat,
                started_at=t,
                success=True,
                error_message=None,
                tokens_used=tokens1,
            )
        )
        t += timedelta(milliseconds=step1_lat)

        # Step 2: Retrieve with slow tool call
        tc_lat = self._sample_log_normal_latency(5800.0, sigma=0.2)
        step2_lat = tc_lat + 400
        tc = SimulatedToolCall(
            tool_call_id=uuid.uuid4(),
            tool_name="search_web",
            arguments={"query": "system reliability deep dive"},
            response={"results_count": 3},
            latency_ms=tc_lat,
            success=True,
            error_message=None,
            called_at=t,
            attempt=1,
        )
        steps.append(
            SimulatedStep(
                step_id=uuid.uuid4(),
                step_number=2,
                step_type="retrieve",
                input={"query": "system reliability deep dive"},
                output={"documents_found": 3},
                latency_ms=step2_lat,
                started_at=t,
                success=True,
                error_message=None,
                tool_calls=[tc],
            )
        )
        t += timedelta(milliseconds=step2_lat)

        # Step 3: Generate with slow LLM response
        step3_lat = self._sample_log_normal_latency(6800.0, sigma=0.2)
        tokens3 = {"prompt_tokens": 750, "completion_tokens": 320, "total_tokens": 1070}
        steps.append(
            SimulatedStep(
                step_id=uuid.uuid4(),
                step_number=3,
                step_type="generate",
                input={"prompt_tokens": 750},
                output={"text": "Deep dive report completed under degraded conditions."},
                latency_ms=step3_lat,
                started_at=t,
                success=True,
                error_message=None,
                tokens_used=tokens3,
            )
        )
        t += timedelta(milliseconds=step3_lat)

        # Step 4: Finalize
        step4_lat = self._sample_log_normal_latency(1500.0, sigma=0.2)
        steps.append(
            SimulatedStep(
                step_id=uuid.uuid4(),
                step_number=4,
                step_type="finalize",
                input={"action": "package"},
                output={"status": "completed"},
                latency_ms=step4_lat,
                started_at=t,
                success=True,
                error_message=None,
            )
        )

        outcome = {"status": "success", "note": "Execution succeeded with high latency warnings"}
        return steps, "succeeded", None, outcome

    def _simulate_repeated_tool_failures(
        self,
        _exec_uuid: uuid.UUID,
        start_time: datetime,
        task_description: str,
    ) -> tuple[
        list[SimulatedStep],
        Literal["succeeded", "failed", "timeout"],
        str | None,
        dict[str, Any] | None,
    ]:
        """Repeated tool failures: Plan succeeds, tool call fails across 3 retries, then execution fails."""
        steps: list[SimulatedStep] = []
        t = start_time

        # Step 1: Plan
        step1_lat = self._sample_log_normal_latency(220.0)
        steps.append(
            SimulatedStep(
                step_id=uuid.uuid4(),
                step_number=1,
                step_type="plan",
                input={"task": task_description},
                output={"plan": ["execute code sandbox", "format output"]},
                latency_ms=step1_lat,
                started_at=t,
                success=True,
                error_message=None,
                tokens_used={"prompt_tokens": 130, "completion_tokens": 55, "total_tokens": 185},
            )
        )
        t += timedelta(milliseconds=step1_lat)

        # Step 2: Tool call with 3 failed retry attempts
        tool_calls: list[SimulatedToolCall] = []
        step_total_lat = 0
        err_msg = "ConnectionRefusedError: Failed to connect to sandbox daemon at 127.0.0.1:8088"

        for attempt in range(1, 4):
            tc_lat = self._sample_log_normal_latency(210.0)
            step_total_lat += tc_lat
            tc = SimulatedToolCall(
                tool_call_id=uuid.uuid4(),
                tool_name="code_eval",
                arguments={"code": "import numpy as np; print(np.mean([1, 2, 3]))"},
                response=None,
                latency_ms=tc_lat,
                success=False,
                error_message=f"{err_msg} (attempt {attempt}/3)",
                called_at=t + timedelta(milliseconds=step_total_lat - tc_lat),
                attempt=attempt,
            )
            tool_calls.append(tc)

        steps.append(
            SimulatedStep(
                step_id=uuid.uuid4(),
                step_number=2,
                step_type="tool_call",
                input={"tool": "code_eval"},
                output=None,
                latency_ms=step_total_lat + 30,
                started_at=t,
                success=False,
                error_message="Tool 'code_eval' failed repeatedly after 3 attempts: ConnectionRefusedError",
                tool_calls=tool_calls,
            )
        )

        exec_err = "Execution failed at step 2: Tool 'code_eval' retry budget exhausted (3 attempts failed)"
        return steps, "failed", exec_err, None

    def _simulate_partial_failure(
        self,
        _exec_uuid: uuid.UUID,
        start_time: datetime,
        task_description: str,
    ) -> tuple[
        list[SimulatedStep],
        Literal["succeeded", "failed", "timeout"],
        str | None,
        dict[str, Any] | None,
    ]:
        """Partial failure: Plan, retrieve, and generate succeed, but validation phase detects schema mismatch."""
        steps: list[SimulatedStep] = []
        t = start_time

        # Step 1: Plan
        step1_lat = self._sample_log_normal_latency(260.0)
        steps.append(
            SimulatedStep(
                step_id=uuid.uuid4(),
                step_number=1,
                step_type="plan",
                input={"task": task_description},
                output={"plan": ["retrieve", "generate", "validate"]},
                latency_ms=step1_lat,
                started_at=t,
                success=True,
                error_message=None,
                tokens_used={"prompt_tokens": 150, "completion_tokens": 70, "total_tokens": 220},
            )
        )
        t += timedelta(milliseconds=step1_lat)

        # Step 2: Retrieve
        step2_tc_lat = self._sample_log_normal_latency(290.0)
        tc = SimulatedToolCall(
            tool_call_id=uuid.uuid4(),
            tool_name="search_web",
            arguments={"query": "data schema verification"},
            response={"results_count": 4},
            latency_ms=step2_tc_lat,
            success=True,
            error_message=None,
            called_at=t,
            attempt=1,
        )
        steps.append(
            SimulatedStep(
                step_id=uuid.uuid4(),
                step_number=2,
                step_type="retrieve",
                input={"query": "data schema verification"},
                output={"documents_found": 4},
                latency_ms=step2_tc_lat + 40,
                started_at=t,
                success=True,
                error_message=None,
                tool_calls=[tc],
            )
        )
        t += timedelta(milliseconds=step2_tc_lat + 40)

        # Step 3: Generate (succeeds)
        step3_lat = self._sample_log_normal_latency(580.0)
        steps.append(
            SimulatedStep(
                step_id=uuid.uuid4(),
                step_number=3,
                step_type="generate",
                input={"context_length": 580},
                output={"raw_output": "{\"answer\": \"Reliability is guaranteed\", \"status\": 200}"},
                latency_ms=step3_lat,
                started_at=t,
                success=True,
                error_message=None,
                tokens_used={"prompt_tokens": 480, "completion_tokens": 180, "total_tokens": 660},
            )
        )
        t += timedelta(milliseconds=step3_lat)

        # Step 4: Validate (fails schema validation)
        val_err = "SchemaValidationError: Generated response missing required key 'confidence_score' in validation schema"
        step4_lat = self._sample_log_normal_latency(95.0)
        steps.append(
            SimulatedStep(
                step_id=uuid.uuid4(),
                step_number=4,
                step_type="validate",
                input={"schema": "MarketAnalysisSchemaV1"},
                output=None,
                latency_ms=step4_lat,
                started_at=t,
                success=False,
                error_message=val_err,
            )
        )

        exec_err = f"Execution failed at validation step 4: {val_err}"
        return steps, "failed", exec_err, None

