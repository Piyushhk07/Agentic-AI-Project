# Synthetic Data Generation Design — Multi-Agent Workload & Telemetry

> **Phase:** 1.4.2 (Design & Specification Only)  
> **Status:** Proposed Design — Pending Review  
> **Hardware Baseline:** NVIDIA GTX 1650 (4 GB VRAM), 8 GB RAM, Intel Core i5, Windows, Docker Desktop  
> **ML Contract Reference:** `backend/app/ml/dataset_contract.py` (`FEATURE_SCHEMA_VERSION = "1.0.0"`)

---

## 1. Purpose & Scope

This specification defines a **CPU-first, reproducible, multi-agent synthetic workload and telemetry generation system** for the Agentic AI Failure Prediction & Self-Healing Platform. Its purpose is to populate PostgreSQL and Redis Streams with realistic, temporally varied execution traces across multiple agent archetypes, tool profiles, and failure/recovery scenarios so that future ML training (XGBoost, Isolation Forest) and SHAP explainability have statistically meaningful, leakage-free data.

**Non-Goals (Explicit):**
- No live LLM API calls (Ollama/Gemini) during synthetic generation.
- No changes to the existing 25-feature ML contract or `target_will_fail` definition.
- No bypassing of the existing `TelemetryGenerator -> StreamProducer -> StreamConsumer -> TelemetryIngestionService` pipeline.
- Synthetic data does **not** prove real-world production model performance; it establishes a controlled benchmark for baseline validation.

---

## 2. Generation Architecture

```
WorkloadSchedule (multi-day UTC clock, diurnal + burst + incident regimes)
        │
        ▼
ArchetypeRegistry (5 agent types) + ToolCatalogue (7 tools, time-varying reliability)
        │
        ▼
MultiAgentSimulator (deterministic seed, 15 scenarios, correlated multi-step traces)
        │
        ├──► PostgreSQL (Agent, Execution, ExecutionStep, ToolCall)
        │
        └──► TelemetryGenerator ──► StreamProducer (Redis Streams)
                                          │
                                          ▼
                                    StreamConsumer ──► TelemetryIngestionService ──► PostgreSQL (telemetry_events)
                                                                                          │
                                                                                          ▼
                                                                    DatasetBuilder ──► TemporalDatasetSplitter (purged)
```

- **Determinism:** A single root `--seed` initializes a master `random.Random(seed)` and `numpy.random.Generator(PCG64(seed))` that derives per-agent, per-day, and per-execution sub-seeds so runs are 100% reproducible.
- **CPU & Memory Budget:** Executions are generated and persisted in configurable micro-batches (default `batch_size = 50`), keeping peak Python + Redis + PostgreSQL memory well within 8 GB RAM.

---

## 3. Agent Archetypes

All 5 `agents.type` values enforced by `agents_type_check` in `backend/app/db/models/agent.py` are modeled:

| Archetype (`agents.type`) | Execution Structure | Typical Steps | Primary Tools Used | Expected Step Latency (Mean) | Common Failure Modes | Telemetry Pattern |
|---|---|---:|---|---|---|
| `react` | Iterative Thought → Action → Observation loop (`plan`, `tool_call`, `reflect`, `finalize`) | 4–10 | `search_web`, `http_api`, `file_processor` | 250–900 ms | Infinite/repeated tool loops, invalid tool response parsing, rate limits | Frequent `step_start`/`step_end`, `tool_retry`, `token_count` growth per loop |
| `langgraph` | Cyclic stateful graph (`plan`, `retrieve`, `tool_call`, `validate`, `reflect`, `finalize`) | 5–12 | `vector_retrieve`, `query_db`, `search_web`, `external_service` | 300–1,200 ms | State validation failure, dependency outage, recovery failure | High `step_type` variety, `recovery_triggered`, `error_raised` on edge transitions |
| `openai_functions` | Structured schema-bound tool dispatch (`plan`, `tool_call`, `generate`, `finalize`) | 3–6 | `http_api`, `query_db`, `code_exec` | 200–750 ms | Schema/argument mismatch, API 4xx/5xx, token/context pressure | Compact step counts, `token_count` spikes on large tool JSON responses |
| `crewai` | Multi-role delegation pipeline (`plan`, `retrieve`, `aggregate`, `reflect`, `finalize`) | 6–14 | `search_web`, `vector_retrieve`, `file_processor`, `external_service` | 400–1,800 ms | Cascading handoff failure, concurrency contention, timeout | High token totals across roles, `latency_spike`, correlated multi-step errors |
| `custom` | Domain-specific deterministic/hybrid pipeline (`plan`, `tool_call`, `validate`, `finalize`) | 2–5 | `query_db`, `code_exec`, `file_processor` | 150–600 ms | Resource exhaustion, code execution errors, partial failure | Lower baseline noise, sharp error spikes on code/DB faults |

Each archetype registers 2–3 distinct `Agent` rows with realistic `config` JSONB payloads (e.g., `expected_steps`, `timeout_ms`, `max_retries`, `concurrency_limit`) so `agent_type_code`, `config_key_count`, and `config_has_expected_steps` carry genuine non-constant variance.

---

## 4. Tool Catalogue

Seven simulated tools replace uniform tool behavior with distinct latency, timeout, rate-limit, and retry profiles:

| Tool Name | Latency Distribution (Log-Normal Mean, $\sigma$) | Timeout Threshold | Base Error Rate | Rate Limit Profile | Retry Behaviour |
|---|---|---:|---:|---|---|
| `search_web` | 340 ms, $\sigma=0.45$ | 8,000 ms | 4.0% | Moderate (bursty 429s during peak hours) | Up to 2 retries with backoff |
| `query_db` | 180 ms, $\sigma=0.35$ | 5,000 ms | 2.0% | High concurrency contention under load | 1–2 retries on transient lock/timeout |
| `http_api` | 420 ms, $\sigma=0.50$ | 10,000 ms | 5.5% | Strict per-minute quota (429 with `retry_after`) | 2–3 retries; degrades under incidents |
| `file_processor` | 550 ms, $\sigma=0.55$ | 15,000 ms | 3.5% | None (CPU/memory bound) | 1 retry; sensitive to `memory_snapshot` pressure |
| `vector_retrieve` | 210 ms, $\sigma=0.30$ | 4,000 ms | 1.5% | None (latency scales with concurrency) | 1 retry |
| `code_exec` | 680 ms, $\sigma=0.65$ | 12,000 ms | 7.0% | Sandbox concurrency cap | No automatic retry on syntax/runtime error |
| `external_service` | 750 ms, $\sigma=0.60$ | 15,000 ms | 6.0% | Upstream quota + incident windows | 2 retries; prone to cascading 503 outages |

Tool reliability is **time-varying**: during scheduled incident or degradation windows, target tools experience elevated base error rates and shifted log-normal latency means.

---

## 5. Scenario Distribution & Realism Strategy

All 15 scenarios defined in `SYNTHETIC_SCENARIO_CATALOG.md` are sampled dynamically based on agent archetype, current workload concurrency, and active temporal regime (normal, degraded, incident, recovery).

**Anti-Shortcut Realism Rules:**
1. Successful executions include **slow successes**, **near-miss degradations**, and **transient-failure recoveries** (so high latency or a single retry does not trivially imply `target_will_fail = 1`).
2. Failure scenarios overlap across archetypes and tools (no 1-to-1 mapping from `agent_type` or `tool_name` to label).
3. Outcomes are determined by simulated execution dynamics + stochastic fault progression, not hardcoded to a fixed target ratio.

---

## 6. Temporal & Workload Design

- **Span:** Configurable multi-week horizon (default **21–30 simulated days** ending at a fixed reference UTC timestamp).
- **Diurnal & Weekly Cycle:** Peak traffic during UTC business hours (08:00–18:00, higher on Mon–Fri); quiet overnight/weekend troughs (15–25% of peak rate).
- **Regimes Over Time:**
  - *Normal operation* (~70% of timeline)
  - *Burst concurrency windows* (10–25 overlapping executions within minutes)
  - *Gradual degradation* (slow latency drift + rising warnings over 6–12 hours before an incident)
  - *Sudden incidents* (e.g., `external_service` outage or `http_api` rate-limit storm for 1–3 hours)
  - *Recovery periods* (post-incident stabilization)
- **Logical Consistency:** Every step's `started_at` advances monotonically; `ToolCall.called_at` falls inside its parent step `[step.started_at, step.started_at + step.latency_ms]`; `completed_at = started_at + duration_ms`.

---

## 7. Dataset Targets (First Substantial Dataset)

| Parameter | Target | Rationale |
|---|---|---|
| **Total Executions** | **2,500** (range: 1,000–5,000) | Sufficient for XGBoost/Isolation Forest without straining 8 GB RAM or PostgreSQL container |
| **Non-Eligible Statuses** | ~3–5% (`cancelled`, `running`) | Tests exclusion & concurrency tracking realistically |
| **Expected Failure Rate** | ~15–25% (emergent, not forced) | Yields ~375–600 positive examples across `failed` + `timeout` |
| **Temporal Span** | 21–30 simulated days | Ensures realistic 30-day lookback warm-up and non-empty purged `train/val/test` splits |
| **Validation/Test Positives** | ≥ 50 positives each in purged `val` & `test` | Required for meaningful PR-AUC, F1, and calibration estimates |

---

## 8. ML Data Integrity Safeguards

1. **Prediction Time (`T`):** Strictly `execution.started_at` (UTC).
2. **Target Contract:** `succeeded -> 0`, `failed / timeout -> 1`, `cancelled / pending / running -> excluded`.
3. **Point-in-Time Features:** All `hist_*` features strictly enforce `completed_at < T` (executions), `called_at + latency_ms < T` (tool calls), and `created_at < T` (telemetry).
4. **Purged Temporal Splits:** Preserves `TemporalDatasetSplitter` (`train.completed_at < min(val.prediction_time)` and `val.completed_at < min(test.prediction_time)`).
5. **Zero New Leakage Vectors:**
   - **Prohibited from ML features:** `scenario` name (stored only in `telemetry_events.payload` / simulator metadata for offline error analysis, NEVER in `FEATURE_COLUMNS`), `error_message`, `outcome`, `status`, `completed_at`, `duration_ms`, and `task_id` patterns encoding scenario names!
   - **Critical rule:** `task_id` must use neutral format (`task-<uuid8>`) and **must not** embed the scenario name (e.g. never `task-timeout-123`).

---

## 9. Integration with Existing Pipeline

The generator **must** flow through the existing production-aligned pipeline:
1. `Agent` rows ensured/created in PostgreSQL (`agents` table).
2. `MultiAgentSimulator` generates `SimulatedExecution` + `SimulatedStep` + `SimulatedToolCall`.
3. Executions, steps, and tool calls persisted to PostgreSQL via SQLAlchemy `AsyncSession`.
4. `TelemetryGenerator.generate_events_for_execution(sim)` converts traces into `TelemetryEventCreate` objects.
5. `StreamProducer.publish_batch(events)` publishes to Redis Streams (`telemetry:events`), respecting `noeviction` backpressure.
6. `StreamConsumer.consume_batch()` drains Redis Streams into PostgreSQL `telemetry_events` via `TelemetryIngestionService.persist_events_batch()`.
7. `DatasetBuilder` + `TemporalDatasetSplitter` extract, validate, purge, and export `ml/datasets/<version>/`.

