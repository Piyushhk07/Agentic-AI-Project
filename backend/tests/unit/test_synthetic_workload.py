"""Unit tests for Task 1.4.2.1 Multi-Agent Synthetic Workload Generator.

Covers:
- All 5 agent archetypes and 7 tool profiles
- All 15 workload scenarios (including near-miss and recovery)
- Identical seed reproducibility vs. different seed divergence
- Timestamp and event-order consistency
- Concurrency, diurnal variation, and memory-efficient batch iteration
- CLI argument validation
- Existing AgentExecutionSimulator backward compatibility
"""

from __future__ import annotations

import random
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.services.agents.multi_agent_simulator import (
    MultiAgentSimulator,
    compute_logical_digest,
)
from app.services.agents.simulator import AgentExecutionSimulator
from app.services.agents.synthetic_run_manager import SyntheticRunManager
from app.services.agents.workload_profiles import (
    ALL_SCENARIOS,
    ARCHETYPE_PROFILES,
    REGIME_MODIFIERS,
    TOOL_PROFILES,
)
from app.services.agents.workload_scheduler import ScheduledExecutionSpec, WorkloadScheduler
from app.services.telemetry.telemetry_generator import TelemetryGenerator


class TestWorkloadProfilesAndScheduler:
    """Tests for profiles, scheduler determinism, regimes, and batching."""

    def test_all_five_archetypes_and_seven_tools_defined(self) -> None:
        assert set(ARCHETYPE_PROFILES.keys()) == {
            "react",
            "langgraph",
            "openai_functions",
            "crewai",
            "custom",
        }
        assert set(TOOL_PROFILES.keys()) == {
            "search_web",
            "query_db",
            "http_api",
            "file_processor",
            "vector_retrieve",
            "code_exec",
            "external_service",
        }
        # Tools must not share identical failure probabilities
        error_rates = {t.base_error_rate for t in TOOL_PROFILES.values()}
        assert len(error_rates) == 7

    def test_scheduler_reproducibility_and_global_rng_isolation(self) -> None:
        """Identical seeds yield identical schedules without mutating global random."""
        random.seed(999)
        before_state = random.getstate()

        start = datetime(2026, 11, 1, 0, 0, 0, tzinfo=UTC)
        end = datetime(2026, 11, 22, 0, 0, 0, tzinfo=UTC)

        s1 = WorkloadScheduler(seed=42, start_date=start, end_date=end)
        s2 = WorkloadScheduler(seed=42, start_date=start, end_date=end)
        s3 = WorkloadScheduler(seed=101, start_date=start, end_date=end)

        batches1 = list(s1.iter_schedule(60, batch_size=25))
        batches2 = list(s2.iter_schedule(60, batch_size=25))
        batches3 = list(s3.iter_schedule(60, batch_size=25))

        assert [len(b) for b in batches1] == [25, 25, 10]
        flat1 = [item for b in batches1 for item in b]
        flat2 = [item for b in batches2 for item in b]
        flat3 = [item for b in batches3 for item in b]

        assert flat1 == flat2
        assert flat1 != flat3
        assert random.getstate() == before_state

    def test_scheduler_chronological_order_and_regimes(self) -> None:
        """Scheduled timestamps are non-decreasing and cover multiple regimes."""
        start = datetime(2026, 11, 1, 0, 0, 0, tzinfo=UTC)
        end = datetime(2026, 11, 22, 0, 0, 0, tzinfo=UTC)
        sched = WorkloadScheduler(seed=42, start_date=start, end_date=end)
        specs = [s for b in sched.iter_schedule(200, batch_size=50) for s in b]

        timestamps = [s.started_at for s in specs]
        assert timestamps == sorted(timestamps)
        regimes_seen = {s.regime for s in specs}
        assert {"normal", "burst", "degraded", "incident", "recovery"}.issubset(regimes_seen)


class TestMultiAgentSimulator:
    """Tests for all 15 scenarios, archetypes, timestamps, and TelemetryGenerator."""

    @pytest.mark.parametrize("archetype", tuple(ARCHETYPE_PROFILES.keys()))
    def test_each_archetype_produces_valid_trace(self, archetype: str) -> None:
        sim = MultiAgentSimulator()
        t0 = datetime(2026, 11, 10, 12, 0, 0, tzinfo=UTC)
        spec = ScheduledExecutionSpec(
            index=0,
            agent_key=f"{archetype}-0",
            archetype=archetype,  # type: ignore[arg-type]
            scenario="normal_success",
            started_at=t0,
            regime="normal",
            regime_modifiers=REGIME_MODIFIERS["normal"],
            concurrency_hint=0,
            execution_seed=12345,
        )
        res = sim.simulate_from_spec(spec, agent_id=uuid.uuid4(), dataset_run_id="unit-run")
        assert res.status == "succeeded"
        assert res.duration_ms > 0
        assert res.completed_at == t0 + timedelta(milliseconds=res.duration_ms)
        assert res.task_id.startswith("task-")
        assert "normal_success" not in res.task_id

    @pytest.mark.parametrize("scenario", ALL_SCENARIOS)
    def test_all_15_scenarios_and_telemetry_consistency(self, scenario: str) -> None:
        """All 15 scenarios emit valid steps, tool calls, and chronologically ordered telemetry."""
        sim = MultiAgentSimulator()
        t0 = datetime(2026, 11, 10, 14, 0, 0, tzinfo=UTC)
        spec = ScheduledExecutionSpec(
            index=0,
            agent_key="langgraph-0",
            archetype="langgraph",
            scenario=scenario,  # type: ignore[arg-type]
            started_at=t0,
            regime="incident" if scenario == "cascading_dependency_failure" else "normal",
            regime_modifiers=REGIME_MODIFIERS["normal"],
            concurrency_hint=5 if scenario == "high_concurrency_workload" else 0,
            execution_seed=777,
        )
        res = sim.simulate_from_spec(spec, agent_id=uuid.uuid4(), dataset_run_id="unit-run")
        assert res.completed_at is not None

        # Verify step and tool call timestamp consistency
        prev_t = res.started_at
        for step in res.steps:
            assert step.started_at >= prev_t
            assert step.latency_ms > 0
            step_end = step.started_at + timedelta(milliseconds=step.latency_ms)
            for tc in step.tool_calls:
                assert step.started_at <= tc.called_at <= step_end
            prev_t = step_end

        events = TelemetryGenerator.generate_events_for_execution(res)  # type: ignore[arg-type]
        assert len(events) >= 2
        ev_times = [e.created_at for e in events if e.created_at is not None]
        assert ev_times == sorted(ev_times)

    def test_recovery_and_near_miss_succeed_with_warning_or_error_telemetry(self) -> None:
        """Recovery after transient failure and near-miss degradation succeed despite faults."""
        sim = MultiAgentSimulator()
        t0 = datetime(2026, 11, 10, 14, 0, 0, tzinfo=UTC)
        for scenario in ("recovery_after_transient_failure", "near_miss_degradation"):
            spec = ScheduledExecutionSpec(
                index=0,
                agent_key="react-0",
                archetype="react",
                scenario=scenario,  # type: ignore[arg-type]
                started_at=t0,
                regime="degraded",
                regime_modifiers=REGIME_MODIFIERS["degraded"],
                concurrency_hint=1,
                execution_seed=42,
            )
            res = sim.simulate_from_spec(spec, agent_id=uuid.uuid4())
            assert res.status == "succeeded"
            events = TelemetryGenerator.generate_events_for_execution(res)  # type: ignore[arg-type]
            assert any(e.severity in ("warning", "error") for e in events)

    def test_logical_digest_reproducibility(self) -> None:
        """Same spec produces identical logical SHA-256 digest."""
        sim = MultiAgentSimulator()
        t0 = datetime(2026, 11, 10, 14, 0, 0, tzinfo=UTC)
        spec = ScheduledExecutionSpec(
            index=0,
            agent_key="crewai-0",
            archetype="crewai",
            scenario="rate_limit",
            started_at=t0,
            regime="burst",
            regime_modifiers=REGIME_MODIFIERS["burst"],
            concurrency_hint=4,
            execution_seed=555,
        )
        aid = uuid.uuid4()
        r1 = sim.simulate_from_spec(spec, agent_id=aid)
        r2 = sim.simulate_from_spec(spec, agent_id=aid)
        assert compute_logical_digest(r1) == compute_logical_digest(r2)

    def test_existing_simulator_backward_compatible(self) -> None:
        """Existing AgentExecutionSimulator behavior remains unchanged."""
        s1 = AgentExecutionSimulator(seed=42).simulate(scenario="success")
        s2 = AgentExecutionSimulator(seed=42).simulate(scenario="tool_timeout")
        assert s1.status == "succeeded"
        assert s2.status == "timeout"


class TestCLIAndCleanupValidation:
    """Tests for CLI argument validation and cleanup run_id guard."""

    def test_cli_validation_rejects_invalid_args(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent.parent.parent
        scripts_dir = str(repo_root / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)

        import seed_synthetic_workload

        parser = seed_synthetic_workload.build_parser()
        with pytest.raises(ValueError, match="--executions"):
            seed_synthetic_workload.validate_args(parser.parse_args(["--executions", "0"]))
        with pytest.raises(ValueError, match="--batch-size"):
            seed_synthetic_workload.validate_args(parser.parse_args(["--batch-size", "0"]))
        with pytest.raises(ValueError, match="--end-date"):
            seed_synthetic_workload.validate_args(
                parser.parse_args(
                    ["--start-date", "2026-11-10T00:00:00Z", "--end-date", "2026-11-01T00:00:00Z"]
                )
            )

    @pytest.mark.asyncio
    async def test_cleanup_requires_non_empty_run_id(self) -> None:
        from unittest.mock import AsyncMock

        with pytest.raises(ValueError, match="Explicit non-empty run_id"):
            await SyntheticRunManager.cleanup_synthetic_run(AsyncMock(), "   ")


class TestMultiStepFailureProgression:
    """Tests for realistic multi-step vs. immediate failure timing."""

    def test_delayed_failure_scenarios_progress_past_step_2(self) -> None:
        """tool_timeout, rate_limit, and cascading_dependency_failure progress to step >= 3."""
        sim = MultiAgentSimulator()
        t0 = datetime(2026, 11, 10, 12, 0, 0, tzinfo=UTC)
        for scenario in ("tool_timeout", "rate_limit", "cascading_dependency_failure", "resource_pressure"):
            spec = ScheduledExecutionSpec(
                index=0,
                agent_key="langgraph-0",
                archetype="langgraph",
                scenario=scenario,  # type: ignore[arg-type]
                started_at=t0,
                regime="normal",
                regime_modifiers=REGIME_MODIFIERS["normal"],
                concurrency_hint=1,
                execution_seed=42,
            )
            res = sim.simulate_from_spec(spec, agent_id=uuid.uuid4(), dataset_run_id="prog-test")
            assert res.status in ("failed", "timeout")
            assert len(res.steps) >= 3

    def test_api_failure_has_both_immediate_and_delayed_paths(self) -> None:
        """api_failure produces both step-2 immediate failures and step-3+ delayed failures."""
        sim = MultiAgentSimulator()
        t0 = datetime(2026, 11, 10, 12, 0, 0, tzinfo=UTC)
        step_counts: set[int] = set()
        for seed in range(1, 30):
            spec = ScheduledExecutionSpec(
                index=seed,
                agent_key="react-0",
                archetype="react",
                scenario="api_failure",
                started_at=t0,
                regime="normal",
                regime_modifiers=REGIME_MODIFIERS["normal"],
                concurrency_hint=0,
                execution_seed=seed,
            )
            res = sim.simulate_from_spec(spec, agent_id=uuid.uuid4())
            step_counts.add(len(res.steps))
        assert 2 in step_counts
        assert any(c >= 3 for c in step_counts)

