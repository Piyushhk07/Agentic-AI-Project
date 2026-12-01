"""Unit tests for AgentExecutionSimulator and TelemetryGenerator.

Verifies:
- All 7 simulation scenarios produce valid, constraint-compliant structures
- Deterministic seeding yields exact reproducible execution traces
- Latency and token distributions behave as expected
- Telemetry event generation strictly complies with DATABASE_SCHEMA.md taxonomy
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from app.services.agents.simulator import (
    DEFAULT_SIMULATOR_AGENT_ID,
    AgentExecutionSimulator,
    SimulatedExecution,
)
from app.services.telemetry.telemetry_generator import TelemetryGenerator

VALID_STEP_TYPES = {
    "plan",
    "retrieve",
    "generate",
    "validate",
    "tool_call",
    "aggregate",
    "reflect",
    "finalize",
}

VALID_EVENT_TYPES = {
    "token_count",
    "latency_spike",
    "context_window_warning",
    "model_timeout",
    "tool_retry",
    "rate_limit_hit",
    "memory_snapshot",
    "step_start",
    "step_end",
    "execution_start",
    "execution_end",
    "error_raised",
    "recovery_triggered",
}

VALID_SEVERITIES = {"debug", "info", "warning", "error", "critical"}


def test_simulator_success_scenario():
    """Verify success scenario produces a 5-step succeeded execution trace."""
    sim = AgentExecutionSimulator(seed=123).simulate(scenario="success")

    assert isinstance(sim, SimulatedExecution)
    assert sim.scenario == "success"
    assert sim.status == "succeeded"
    assert sim.error_message is None
    assert sim.agent_id == DEFAULT_SIMULATOR_AGENT_ID
    assert len(sim.steps) == 5
    assert sim.duration_ms > 0
    assert sim.total_tokens > 0
    assert sim.completed_at >= sim.started_at

    for step in sim.steps:
        assert step.step_type in VALID_STEP_TYPES
        assert step.latency_ms >= 10
        assert step.success is True
        assert step.error_message is None

    # Check tool calls
    assert len(sim.all_tool_calls) == 2
    for tc in sim.all_tool_calls:
        assert tc.latency_ms >= 10
        assert tc.success is True
        assert tc.error_message is None


def test_simulator_tool_timeout_scenario():
    """Verify tool_timeout scenario exceeds threshold and yields timeout status."""
    sim = AgentExecutionSimulator(seed=456).simulate(scenario="tool_timeout")

    assert sim.scenario == "tool_timeout"
    assert sim.status == "timeout"
    assert sim.error_message is not None
    assert "timeout" in sim.error_message.lower()

    # Step 2 must be the timed out tool call
    failed_steps = [s for s in sim.steps if not s.success]
    assert len(failed_steps) == 1
    failed_step = failed_steps[0]
    assert failed_step.step_type == "tool_call"
    assert failed_step.latency_ms > 10000

    assert len(failed_step.tool_calls) == 1
    tc = failed_step.tool_calls[0]
    assert tc.success is False
    assert tc.latency_ms > 10000
    assert "timeout" in (tc.error_message or "").lower()


def test_simulator_api_failure_scenario():
    """Verify api_failure scenario reflects 503 error and failed status."""
    sim = AgentExecutionSimulator(seed=789).simulate(scenario="api_failure")

    assert sim.scenario == "api_failure"
    assert sim.status == "failed"
    assert "503" in (sim.error_message or "")

    failed_step = sim.steps[-1]
    assert failed_step.success is False
    assert len(failed_step.tool_calls) == 1
    assert failed_step.tool_calls[0].success is False


def test_simulator_rate_limit_scenario():
    """Verify rate_limit scenario triggers 429 quota failure."""
    sim = AgentExecutionSimulator(seed=101).simulate(scenario="rate_limit")

    assert sim.scenario == "rate_limit"
    assert sim.status == "failed"
    assert "429" in (sim.error_message or "")
    assert not sim.steps[-1].success


def test_simulator_high_latency_scenario():
    """Verify high_latency scenario succeeds but exhibits elevated step latencies."""
    sim = AgentExecutionSimulator(seed=202).simulate(scenario="high_latency")

    assert sim.scenario == "high_latency"
    assert sim.status == "succeeded"
    assert sim.error_message is None

    # Step latencies should be elevated (> 3000ms for major steps)
    major_steps = [s for s in sim.steps if s.step_type in {"plan", "retrieve", "generate"}]
    for step in major_steps:
        assert step.latency_ms > 3000


def test_simulator_repeated_tool_failures_scenario():
    """Verify repeated_tool_failures attempts retries before failing."""
    sim = AgentExecutionSimulator(seed=303).simulate(scenario="repeated_tool_failures")

    assert sim.scenario == "repeated_tool_failures"
    assert sim.status == "failed"
    assert len(sim.all_tool_calls) == 3

    # All attempts should have failed with attempt counters 1, 2, 3
    for i, tc in enumerate(sim.all_tool_calls, start=1):
        assert tc.attempt == i
        assert tc.success is False


def test_simulator_partial_failure_scenario():
    """Verify partial_failure allows early steps to succeed but fails on validation."""
    sim = AgentExecutionSimulator(seed=404).simulate(scenario="partial_failure")

    assert sim.scenario == "partial_failure"
    assert sim.status == "failed"
    assert len(sim.steps) == 4

    # Steps 1 to 3 succeeded
    assert sim.steps[0].success is True
    assert sim.steps[1].success is True
    assert sim.steps[2].success is True

    # Step 4 validate failed
    val_step = sim.steps[3]
    assert val_step.step_type == "validate"
    assert val_step.success is False
    assert "SchemaValidationError" in (val_step.error_message or "")


def test_simulator_deterministic_seeding():
    """Verify identical seeds produce byte-identical execution metrics and latencies."""
    base_t = datetime(2026, 11, 20, 10, 0, 0, tzinfo=UTC)
    agent_id = uuid.uuid4()

    sim_a = AgentExecutionSimulator(seed=999).simulate(
        scenario="success",
        agent_id=agent_id,
        task_id="task-det-1",
        base_time=base_t,
    )
    sim_b = AgentExecutionSimulator(seed=999).simulate(
        scenario="success",
        agent_id=agent_id,
        task_id="task-det-1",
        base_time=base_t,
    )

    assert sim_a.duration_ms == sim_b.duration_ms
    assert sim_a.total_tokens == sim_b.total_tokens
    assert len(sim_a.steps) == len(sim_b.steps)

    for step_a, step_b in zip(sim_a.steps, sim_b.steps):
        assert step_a.step_type == step_b.step_type
        assert step_a.latency_ms == step_b.latency_ms
        assert step_a.tokens_used == step_b.tokens_used


def test_telemetry_generator_taxonomy_and_ordering():
    """Verify TelemetryGenerator produces strictly ordered and schema-compliant events."""
    sim = AgentExecutionSimulator(seed=555).simulate(scenario="repeated_tool_failures")
    events = TelemetryGenerator.generate_events_for_execution(sim)

    assert len(events) >= 5
    assert events[0].event_type == "execution_start"
    assert events[-1].event_type == "execution_end"

    # Verify chronological ordering
    for i in range(len(events) - 1):
        assert events[i].created_at <= events[i + 1].created_at

    # Verify taxonomy constraints
    for ev in events:
        assert ev.event_type in VALID_EVENT_TYPES
        assert ev.severity in VALID_SEVERITIES
        assert ev.execution_id == sim.execution_id

    # Verify presence of tool_retry and error_raised for this scenario
    event_types = [ev.event_type for ev in events]
    assert "tool_retry" in event_types
    assert "error_raised" in event_types

