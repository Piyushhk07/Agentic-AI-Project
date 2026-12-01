"""Reproducible Multi-Day Workload Scheduler.

Generates a chronological, memory-efficient stream of ScheduledExecutionSpec
objects over a configurable UTC date range with:
- Isolated random.Random(seed) (never touches global random state)
- Diurnal (hour-of-day) and weekly (weekday vs weekend) traffic variation
- Quiet periods, burst concurrency windows, gradual degradation, incidents,
  and post-incident recovery regimes
- Regime-aware, archetype-aware scenario sampling without trivial 1-to-1
  target shortcuts
"""

from __future__ import annotations

import random
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.services.agents.workload_profiles import (
    ARCHETYPE_PROFILES,
    REGIME_MODIFIERS,
    ArchetypeType,
    ExpandedScenarioType,
    RegimeModifiers,
    WorkloadRegimeType,
)


@dataclass(frozen=True)
class ScheduledExecutionSpec:
    """Single scheduled execution slot produced by WorkloadScheduler."""

    index: int
    agent_key: str
    archetype: ArchetypeType
    scenario: ExpandedScenarioType
    started_at: datetime
    regime: WorkloadRegimeType
    regime_modifiers: RegimeModifiers
    concurrency_hint: int
    execution_seed: int
    force_non_eligible_status: str | None = None


class WorkloadScheduler:
    """Deterministic multi-day scheduler for synthetic multi-agent workloads."""

    def __init__(
        self,
        seed: int = 42,
        start_date: datetime | None = None,
        end_date: datetime | None = None,
    ) -> None:
        """Initialize the scheduler with an isolated RNG and date range.

        Args:
            seed: Deterministic seed for isolated random generation.
            start_date: Inclusive UTC start timestamp (defaults to 21 days before end_date).
            end_date: Inclusive UTC end timestamp (defaults to 2026-11-30T00:00:00Z).
        """
        self.seed = seed
        self._rng = random.Random(seed)
        self.end_date = self._ensure_utc(end_date or datetime(2026, 11, 30, 0, 0, 0, tzinfo=UTC))
        self.start_date = self._ensure_utc(start_date or (self.end_date - timedelta(days=21)))
        if self.end_date <= self.start_date:
            raise ValueError("end_date must be strictly after start_date")

    @staticmethod
    def _ensure_utc(dt: datetime) -> datetime:
        return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)

    def _classify_regime(self, ts: datetime) -> WorkloadRegimeType:
        """Assign a deterministic temporal regime based on position in [start_date, end_date]."""
        total_secs = max(1.0, (self.end_date - self.start_date).total_seconds())
        progress = (ts - self.start_date).total_seconds() / total_secs

        # Deterministic multi-regime timeline across the date span
        if 0.30 <= progress < 0.36:
            return "degraded"
        if 0.36 <= progress < 0.41:
            return "incident"
        if 0.41 <= progress < 0.46:
            return "recovery"
        if 0.68 <= progress < 0.74:
            return "burst"
        if 0.80 <= progress < 0.84:
            return "degraded"
        if 0.84 <= progress < 0.87:
            return "incident"
        if 0.87 <= progress < 0.91:
            return "recovery"
        return "normal"

    def _diurnal_weight(self, ts: datetime, regime: WorkloadRegimeType) -> float:
        """Compute relative arrival intensity for UTC hour and day of week."""
        hour = ts.hour
        is_weekend = ts.weekday() >= 5
        # Peak UTC business hours (08:00-18:00), quiet overnight (00:00-05:00)
        if 8 <= hour <= 18:
            hour_weight = 1.0
        elif 6 <= hour < 8 or 19 <= hour <= 22:
            hour_weight = 0.55
        else:
            hour_weight = 0.20

        day_weight = 0.45 if is_weekend else 1.0
        regime_boost = 1.6 if regime == "burst" else 1.0
        return hour_weight * day_weight * regime_boost

    def _sample_timestamps(self, count: int) -> list[datetime]:
        """Sample *count* chronologically ordered UTC timestamps with diurnal + burst variation."""
        total_secs = (self.end_date - self.start_date).total_seconds()
        timestamps: list[datetime] = []

        # Rejection sampling against diurnal/weekly/burst intensity
        while len(timestamps) < count:
            offset_secs = self._rng.uniform(0.0, total_secs)
            candidate = self.start_date + timedelta(seconds=offset_secs)
            regime = self._classify_regime(candidate)
            accept_prob = min(1.0, self._diurnal_weight(candidate, regime))
            if self._rng.random() <= accept_prob:
                timestamps.append(candidate)

        timestamps.sort()
        return timestamps

    def _pick_scenario(
        self,
        regime: WorkloadRegimeType,
        concurrency_hint: int,
    ) -> ExpandedScenarioType:
        """Sample a scenario conditioned on temporal regime and concurrency."""
        if regime == "normal":
            choices: list[tuple[ExpandedScenarioType, float]] = [
                ("normal_success", 0.56),
                ("slow_success", 0.14),
                ("recovery_after_transient_failure", 0.08),
                ("near_miss_degradation", 0.07),
                ("tool_timeout", 0.03),
                ("api_failure", 0.03),
                ("rate_limit", 0.02),
                ("repeated_tool_failures", 0.02),
                ("partial_failure", 0.02),
                ("invalid_tool_response", 0.015),
                ("agent_reasoning_loop", 0.015),
            ]
        elif regime == "burst":
            choices = [
                ("normal_success", 0.35),
                ("high_concurrency_workload", 0.28),
                ("slow_success", 0.12),
                ("rate_limit", 0.10),
                ("near_miss_degradation", 0.06),
                ("tool_timeout", 0.05),
                ("recovery_after_transient_failure", 0.04),
            ]
        elif regime == "degraded":
            choices = [
                ("normal_success", 0.32),
                ("slow_success", 0.18),
                ("near_miss_degradation", 0.14),
                ("recovery_after_transient_failure", 0.10),
                ("resource_pressure", 0.08),
                ("tool_timeout", 0.07),
                ("recovery_failure", 0.06),
                ("api_failure", 0.05),
            ]
        elif regime == "incident":
            choices = [
                ("cascading_dependency_failure", 0.24),
                ("api_failure", 0.18),
                ("tool_timeout", 0.16),
                ("recovery_failure", 0.12),
                ("rate_limit", 0.10),
                ("repeated_tool_failures", 0.06),
                ("recovery_after_transient_failure", 0.06),
                ("normal_success", 0.08),
            ]
        else:  # recovery
            choices = [
                ("normal_success", 0.48),
                ("recovery_after_transient_failure", 0.18),
                ("slow_success", 0.14),
                ("near_miss_degradation", 0.10),
                ("partial_failure", 0.05),
                ("recovery_failure", 0.05),
            ]

        if concurrency_hint >= 4 and regime == "normal" and self._rng.random() < 0.20:
            return "high_concurrency_workload"

        scenarios, weights = zip(*choices, strict=True)
        return self._rng.choices(scenarios, weights=weights, k=1)[0]

    def iter_schedule(
        self,
        total_executions: int,
        batch_size: int = 50,
    ) -> Iterator[list[ScheduledExecutionSpec]]:
        """Yield scheduled executions in memory-efficient batches.

        Args:
            total_executions: Total number of executions to schedule.
            batch_size: Number of ScheduledExecutionSpec items per yielded batch.

        Yields:
            Lists of ScheduledExecutionSpec sorted chronologically.
        """
        if total_executions < 0:
            raise ValueError("total_executions must be >= 0")
        if batch_size < 1:
            raise ValueError("batch_size must be >= 1")
        if total_executions == 0:
            return

        timestamps = self._sample_timestamps(total_executions)
        archetypes = tuple(ARCHETYPE_PROFILES.keys())
        archetype_weights = (0.24, 0.26, 0.20, 0.18, 0.12)

        batch: list[ScheduledExecutionSpec] = []
        recent_starts: list[datetime] = []

        for idx, ts in enumerate(timestamps):
            # Approximate local concurrency from recent starts within last 2 minutes
            cutoff = ts - timedelta(minutes=2)
            recent_starts = [t for t in recent_starts if t >= cutoff]
            regime = self._classify_regime(ts)
            modifiers = REGIME_MODIFIERS[regime]
            concurrency_hint = len(recent_starts) + modifiers.burst_concurrency_boost
            recent_starts.append(ts)

            archetype = self._rng.choices(archetypes, weights=archetype_weights, k=1)[0]
            profile = ARCHETYPE_PROFILES[archetype]
            variant_idx = self._rng.randrange(profile.variant_count)
            agent_key = f"{archetype}-{variant_idx}"

            scenario = self._pick_scenario(regime, concurrency_hint)

            # ~3% non-eligible statuses ('cancelled' or 'running' near end of window)
            non_eligible: str | None = None
            roll = self._rng.random()
            if roll < 0.025:
                non_eligible = "cancelled"
            elif roll < 0.035 and idx >= total_executions - max(1, int(total_executions * 0.05)):
                non_eligible = "running"

            exec_seed = self._rng.getrandbits(64)
            batch.append(
                ScheduledExecutionSpec(
                    index=idx,
                    agent_key=agent_key,
                    archetype=archetype,
                    scenario=scenario,
                    started_at=ts,
                    regime=regime,
                    regime_modifiers=modifiers,
                    concurrency_hint=concurrency_hint,
                    execution_seed=exec_seed,
                    force_non_eligible_status=non_eligible,
                )
            )
            if len(batch) >= batch_size:
                yield batch
                batch = []

        if batch:
            yield batch

