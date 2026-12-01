"""Synthetic Telemetry Event Generator.

Generates structured, time-correlated telemetry events conforming to
the 13-event telemetry taxonomy defined in DATABASE_SCHEMA.md Section 3.5.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

from app.schemas.telemetry_schemas import TelemetryEventCreate
from app.services.agents.simulator import SimulatedExecution, SimulatedStep


class TelemetryGenerator:
    """Produces structured telemetry event series for simulated agent executions."""

    @staticmethod
    def generate_events_for_execution(sim: SimulatedExecution) -> list[TelemetryEventCreate]:
        """Convert a SimulatedExecution into an ordered series of TelemetryEventCreate objects.

        Args:
            sim: The simulated agent execution object.

        Returns:
            List of TelemetryEventCreate objects ordered by created_at.
        """
        events: list[TelemetryEventCreate] = []

        # 1. Execution Start Event
        events.append(
            TelemetryEventCreate(
                event_id=uuid.uuid4(),
                execution_id=sim.execution_id,
                event_type="execution_start",
                severity="info",
                created_at=sim.started_at,
                payload={
                    "task_id": sim.task_id,
                    "agent_id": str(sim.agent_id),
                    "scenario": sim.scenario,
                    "task_description": sim.task_description,
                },
            )
        )

        # 2. Step and In-Step Events
        for step in sim.steps:
            step_events = TelemetryGenerator._generate_step_events(sim.execution_id, step)
            events.extend(step_events)

        # 3. Execution End Event
        exec_end_severity = "info" if sim.status == "succeeded" else "error"
        events.append(
            TelemetryEventCreate(
                event_id=uuid.uuid4(),
                execution_id=sim.execution_id,
                event_type="execution_end",
                severity=exec_end_severity,
                created_at=sim.completed_at,
                payload={
                    "status": sim.status,
                    "duration_ms": sim.duration_ms,
                    "total_steps": len(sim.steps),
                    "total_tokens": sim.total_tokens,
                    "error_message": sim.error_message,
                    "scenario": sim.scenario,
                },
            )
        )

        # Ensure events are sorted strictly by creation timestamp
        events.sort(key=lambda e: e.created_at or sim.started_at)
        return events

    @staticmethod
    def _generate_step_events(
        execution_id: uuid.UUID,
        step: SimulatedStep,
    ) -> list[TelemetryEventCreate]:
        """Generate all telemetry events occurring during a single execution step."""
        events: list[TelemetryEventCreate] = []
        step_t = step.started_at

        # Step Start
        events.append(
            TelemetryEventCreate(
                event_id=uuid.uuid4(),
                execution_id=execution_id,
                event_type="step_start",
                severity="info",
                created_at=step_t,
                payload={
                    "step_number": step.step_number,
                    "step_type": step.step_type,
                    "input_keys": list(step.input.keys()) if step.input else [],
                },
            )
        )

        # Tool calls within step
        for tc in step.tool_calls:
            tc_end_time = tc.called_at + timedelta(milliseconds=tc.latency_ms)

            # Check if this tool call represents a retry attempt
            if tc.attempt > 1:
                events.append(
                    TelemetryEventCreate(
                        event_id=uuid.uuid4(),
                        execution_id=execution_id,
                        event_type="tool_retry",
                        severity="warning",
                        created_at=tc.called_at,
                        payload={
                            "tool_name": tc.tool_name,
                            "attempt": tc.attempt,
                            "error": tc.error_message,
                            "step_number": step.step_number,
                        },
                    )
                )

            # Check for tool timeout
            if not tc.success and "timeout" in (tc.error_message or "").lower():
                events.append(
                    TelemetryEventCreate(
                        event_id=uuid.uuid4(),
                        execution_id=execution_id,
                        event_type="model_timeout",
                        severity="error",
                        created_at=tc_end_time,
                        payload={
                            "tool_name": tc.tool_name,
                            "timeout_ms": tc.latency_ms,
                            "error_message": tc.error_message,
                            "step_number": step.step_number,
                        },
                    )
                )
            elif not tc.success:
                # General tool failure event
                events.append(
                    TelemetryEventCreate(
                        event_id=uuid.uuid4(),
                        execution_id=execution_id,
                        event_type="error_raised",
                        severity="error",
                        created_at=tc_end_time,
                        payload={
                            "tool_name": tc.tool_name,
                            "error_type": "ToolExecutionError",
                            "error_message": tc.error_message,
                            "step_number": step.step_number,
                        },
                    )
                )

        # Token count telemetry for LLM steps
        if step.tokens_used and step.tokens_used.get("total_tokens", 0) > 0:
            token_t = step_t + timedelta(milliseconds=max(5, int(step.latency_ms * 0.6)))
            events.append(
                TelemetryEventCreate(
                    event_id=uuid.uuid4(),
                    execution_id=execution_id,
                    event_type="token_count",
                    severity="info",
                    created_at=token_t,
                    payload={
                        "step_number": step.step_number,
                        "model": "qwen2.5:1.5b-instruct-q4_K_M",
                        "prompt_tokens": step.tokens_used.get("prompt_tokens", 0),
                        "completion_tokens": step.tokens_used.get("completion_tokens", 0),
                        "total_tokens": step.tokens_used.get("total_tokens", 0),
                    },
                )
            )

        # Latency spike event if step latency is abnormally high (> 3000ms)
        if step.latency_ms >= 3000:
            spike_t = step_t + timedelta(milliseconds=int(step.latency_ms * 0.8))
            events.append(
                TelemetryEventCreate(
                    event_id=uuid.uuid4(),
                    execution_id=execution_id,
                    event_type="latency_spike",
                    severity="warning",
                    created_at=spike_t,
                    payload={
                        "step_number": step.step_number,
                        "step_type": step.step_type,
                        "latency_ms": step.latency_ms,
                        "threshold_ms": 3000,
                    },
                )
            )

        # Rate limit hit event if step failed due to rate limiting
        if not step.success and step.error_message and "ratelimit" in step.error_message.lower():
            rate_t = step_t + timedelta(milliseconds=step.latency_ms)
            events.append(
                TelemetryEventCreate(
                    event_id=uuid.uuid4(),
                    execution_id=execution_id,
                    event_type="rate_limit_hit",
                    severity="warning",
                    created_at=rate_t,
                    payload={
                        "step_number": step.step_number,
                        "step_type": step.step_type,
                        "status_code": 429,
                        "error_message": step.error_message,
                    },
                )
            )

        # Step error raised if step failed and not a pure tool error
        if not step.success and not step.tool_calls and step.error_message:
            step_err_t = step_t + timedelta(milliseconds=step.latency_ms)
            events.append(
                TelemetryEventCreate(
                    event_id=uuid.uuid4(),
                    execution_id=execution_id,
                    event_type="error_raised",
                    severity="error",
                    created_at=step_err_t,
                    payload={
                        "step_number": step.step_number,
                        "step_type": step.step_type,
                        "error_message": step.error_message,
                    },
                )
            )

        # Step End Event
        step_end_t = step_t + timedelta(milliseconds=step.latency_ms)
        events.append(
            TelemetryEventCreate(
                event_id=uuid.uuid4(),
                execution_id=execution_id,
                event_type="step_end",
                severity="info" if step.success else "error",
                created_at=step_end_t,
                payload={
                    "step_number": step.step_number,
                    "step_type": step.step_type,
                    "latency_ms": step.latency_ms,
                    "success": step.success,
                },
            )
        )

        return events

