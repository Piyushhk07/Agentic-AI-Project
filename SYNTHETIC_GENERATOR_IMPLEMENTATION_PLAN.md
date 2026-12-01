# Synthetic Generator Implementation Plan

> **Phase:** 1.4.2 (Design & Specification Only)  
> **Constraint:** Planning only — implementation begins in a subsequent approved task.

---

## 1. Proposed Module Structure

Following `AGENTS.md` Section 2 (Directory Structure) and Architecture Rule #3 (no cross-service imports):

```
backend/app/services/agents/
├── simulator.py                  # Existing single-execution simulator (kept backward-compatible)
├── workload_profiles.py          # NEW: 5 agent archetypes + 7 tool profiles + regime definitions
├── workload_scheduler.py         # NEW: Multi-day UTC timeline, diurnal/burst/incident generator
└── multi_agent_simulator.py      # NEW: 15-scenario trace builder using profiles + seed

scripts/
└── seed_synthetic_workload.py    # NEW: CLI to run batched generation -> PG + Redis -> Consumer
```

---

## 2. Existing Files Reused vs. Modified

### Reused Without Modification
- `backend/app/db/models/agent.py`, `execution.py`, `telemetry.py` — no schema or migration changes required.
- `backend/app/services/telemetry/telemetry_generator.py` — converts `SimulatedExecution` to `TelemetryEventCreate`.
- `backend/app/services/telemetry/stream_producer.py` — publishes telemetry events to Redis Streams (`publish_batch`).
- `backend/app/services/telemetry/stream_consumer.py` — consumes Redis Streams and persists to PostgreSQL via `TelemetryIngestionService`.
- `backend/app/ml/dataset_builder.py`, `feature_pipeline.py`, `dataset_splitter.py`, `dataset_validator.py`, `dataset_contract.py` — **untouched**.
- `scripts/generate_ml_dataset.py` — **untouched**; runs after seeding to export & validate splits.

### Minimal Updates Required During Implementation
- `backend/app/schemas/execution_schemas.py` — optionally extend `SimulationScenarioType` if new scenarios are exposed via `/api/v1/executions/simulate` (or keep extended scenarios internal to `multi_agent_simulator.py` to avoid changing existing API contracts).
- `backend/app/services/agents/README.md` — document new workload modules per `AGENTS.md` §10.1.

---

## 3. Implementation Sequence (Future Task 1.4.2.1)

1. **Phase A — Profiles & Scheduler (`workload_profiles.py`, `workload_scheduler.py`):**
   - Define the 5 agent archetype configs, 7 tool latency/error/rate-limit profiles, and deterministic multi-day regime timeline (normal, burst, gradual degradation, incident, recovery).
2. **Phase B — Multi-Agent Scenario Engine (`multi_agent_simulator.py`):**
   - Implement the 15 scenarios producing `SimulatedExecution` / `SimulatedStep` / `SimulatedToolCall` dataclasses with neutral `task_id`s (`task-<uuid8>`).
3. **Phase C — Batched Pipeline Runner (`scripts/seed_synthetic_workload.py`):**
   - Register the 10–15 synthetic `Agent` rows (idempotent by `name`).
   - Process executions in micro-batches (`batch_size=50`): persist `Execution`/`ExecutionStep`/`ToolCall` -> `TelemetryGenerator` -> `StreamProducer.publish_batch()` -> `StreamConsumer.consume_batch()` -> `db.commit()`.
   - Drain Redis Streams cleanly after each batch to respect `noeviction` memory limits.
4. **Phase D — Dataset Generation & Quality Gate:**
   - Run `scripts/generate_ml_dataset.py --output-dir ml/datasets/v2 --lookback-days 30` and verify all acceptance criteria in `SYNTHETIC_DATA_QUALITY_PLAN.md`.

---

## 4. Test Strategy

1. **Unit Tests (`backend/tests/unit/test_synthetic_workload.py`):**
   - Seed determinism (same seed -> identical execution/tool/event sequence).
   - All 5 archetypes and 7 tools produce valid, non-negative latencies and valid `step_type` / `event_type` enums.
   - All 15 scenarios satisfy timestamp monotonicity (`started_at <= step.started_at <= called_at <= completed_at`).
   - Neutral `task_id` check (zero scenario leakage).
2. **Integration Tests (`backend/tests/integration/test_synthetic_workload_pipeline.py`):**
   - Run a small batch (e.g., 30 executions across 3 days) through `MultiAgentSimulator -> TelemetryGenerator -> StreamProducer -> StreamConsumer -> PostgreSQL -> DatasetBuilder -> TemporalDatasetSplitter` and verify `quality_report.is_valid == True`.
3. **Regression:** Re-run complete `pytest` suite and `ruff check`.

---

## 5. Performance & Hardware Considerations (8 GB RAM / GTX 1650 / Windows)

- **No LLM / GPU usage:** Pure CPU Python + NumPy/random; 0 MB VRAM used.
- **Bounded Redis & DB footprint:** Micro-batching (`batch_size=50`) + immediate `StreamConsumer` drain after each batch prevents Redis `maxmemory` (`noeviction`) backpressure errors and keeps Python heap < 150 MB.
- **Estimated Runtime:** Generating, streaming, and persisting 2,500 executions (~20,000 steps/tool calls, ~45,000 telemetry events) in 50-execution batches is estimated at ~30–90 seconds locally on Docker Desktop PostgreSQL + Redis.

