# Task 1.8.0 — Real Agent-Runner Integration Architecture & Instrumentation SDK Design

## 1. Current Execution Architecture Audit

### 1.1 Existing Persistence Models
- **`Agent` (`agents`):** Stores `agent_id` (UUID PK), `name` (unique), `type` (`'langgraph'`, `'react'`, `'custom'`, `'openai_functions'`, `'crewai'`), and `config` (JSONB).
- **`Execution` (`executions`):** Stores `execution_id` (UUID PK), `agent_id` (FK -> `agents.agent_id`), `task_id` (string), `status` (`pending`, `running`, `succeeded`, `failed`, `cancelled`, `timeout`), `started_at`, `completed_at` (`>= started_at`), `error_message`, and `outcome` (JSONB).
- **`ExecutionStep` (`execution_steps`):** Stores `step_id` (UUID PK), `execution_id` (FK), `step_number` (unique per execution), `step_type` (`plan`, `retrieve`, `generate`, `validate`, `tool_call`, `aggregate`, `reflect`, `finalize`), `input`, `output`, `latency_ms` (`>= 0`), and `started_at`.
- **`ToolCall` (`tool_calls`):** Stores `tool_call_id` (UUID PK), `execution_id` (FK), `step_id` (nullable FK), `tool_name`, `arguments`, `response`, `latency_ms` (`>= 0`), `success`, `error_message` (`success = TRUE OR error_message IS NOT NULL`), and `called_at`.
- **`TelemetryEvent` (`telemetry_events`):** Range-partitioned by `created_at` with composite PK `(event_id, created_at)`, `execution_id`, `event_type` (`token_count`, `latency_spike`, `context_window_warning`, `model_timeout`, `tool_retry`, `rate_limit_hit`, `memory_snapshot`, `step_start`, `step_end`, `execution_start`, `execution_end`, `error_raised`, `recovery_triggered`), `payload` (JSONB), and `severity`.

### 1.2 Existing Ingestion, Prediction, RCA, & Recovery Pipelines
- **Telemetry Ingestion & Stream Consumer:** `TelemetryIngestionService.persist_events_batch()` performs idempotent batch inserts into `telemetry_events` using `ON CONFLICT (event_id, created_at) DO NOTHING`. `StreamConsumer` reads from `telemetry:events` and acknowledges messages after PostgreSQL commit.
- **Shadow Prediction Pipeline:** `ShadowStreamProducer` / `ShadowStreamWorker` (`telemetry:shadow_checkpoints`) and `ShadowPredictionService` evaluate point-in-time checkpoints (`early_step_2`, `mid_50pct`) using the validated 23-feature Variant B XGBoost model and Platt calibrator (`threshold = 0.58`), reading directly from `Agent`, `Execution`, `ExecutionStep`, `ToolCall`, and `TelemetryEvent`.
- **Evidence-Grounded RCA & Human-Approved Recovery:** `RcaService` collects evidence from `executions`, `execution_steps`, `tool_calls`, and `telemetry_events`. Recovery proposals (`recovery_proposals`) require human approval (`REVIEWER`/`ADMIN`) and remain simulator-only (`recovery_execution_enabled = False`, `dry_run_enabled = True`, `autonomous_execution_enabled = False`).
- **Authentication & RBAC:** Human users authenticate via Argon2id + JWT (`Authorization: Bearer`) + HttpOnly refresh cookies (`auth_service.py`, `rbac.py`).

### 1.3 Existing Interfaces Reusable Without Modification
- `Execution`, `ExecutionStep`, `ToolCall`, and `TelemetryEvent` tables and relationships.
- `ShadowPredictionService` (23-feature point-in-time extractor and calibrated XGBoost scorer).
- `TelemetryIngestionService` and `StreamConsumer` (`telemetry:events`).
- `RcaService` evidence collector and observability APIs (`/api/v1/observability/*`).

---

## 2. Integration Gaps
1. **No Agent-Specific Auth Model:** No credential entity exists for external agent processes; reusing human JWTs or `X-Reviewer-Id` would violate least-privilege boundaries.
2. **No Framework-Neutral Event Ingestion Endpoint:** Existing `/api/v1/telemetry` accepts raw `TelemetryEventCreate` tied to pre-existing simulator executions and requires no agent credential scoping.
3. **No Event Receipt Deduplication Table:** `telemetry_events` deduplicates on `(event_id, created_at)`, which does not guard against a retried event arriving with a different timestamp or prevent duplicate side-effects on `ExecutionStep` / `ToolCall`.
4. **No Python Instrumentation SDK:** External Python agents lack a lightweight, non-blocking, secret-redacting SDK for emitting structured execution, step, tool, LLM, and retry events.

---

## 3. Framework-Neutral Event Contract (`schema_version = "1.0.0"`)

### 3.1 Supported Event Types
- Execution lifecycle: `execution.started`, `execution.completed`, `execution.failed`
- Step lifecycle: `step.started`, `step.completed`, `step.failed`
- Tool lifecycle: `tool.started`, `tool.completed`, `tool.failed`
- LLM lifecycle: `llm.requested`, `llm.completed`, `llm.failed`
- Retry lifecycle: `retry.started`, `retry.completed`

### 3.2 Canonical Fields
| Field | Type | Required | Description |
|---|---|---|---|
| `event_id` | UUID | Yes | Stable client-generated event identifier |
| `event_type` | Literal[...] | Yes | One of the 14 canonical event types |
| `schema_version` | str (`"1.0.0"`) | Yes | Contract version |
| `execution_id` | UUID | Yes | Execution correlation UUID |
| `agent_id` | UUID \| None | Optional | Authenticated agent UUID (server enforces credential `agent_id`) |
| `trace_id` | str | Yes | Distributed trace identifier |
| `span_id` | str | Yes | Current span identifier |
| `parent_span_id` | str \| None | Optional | Parent span identifier for nested steps/tools |
| `timestamp` | datetime (UTC) | Yes | ISO-8601 UTC timestamp |
| `sequence_number` | int (`>= 0`) | Yes | Monotonic per-execution event sequence |
| `step_id` | UUID \| None | Optional | Step UUID when inside a step |
| `tool_name` | str \| None | Optional | Tool name for `tool.*` events |
| `duration_ms` | int \| None | Optional | Non-negative duration in milliseconds |
| `status` | str \| None | Optional | Execution/step/tool status string |
| `error_type` | str \| None | Optional | Exception class name on failure |
| `error_message` | str \| None | Optional | Redacted error summary |
| `metadata` | dict[str, Any] | Yes (default `{}`) | Redacted extensible metadata (step_type, token counts, model, retry attempt, etc.) |

---

## 4. SDK Architecture (`packages/agent_observability/`)
- `events.py` / `schemas.py`: Pydantic v2 models (`AgentEvent`, `AgentEventBatch`) with strict validation, UTC timestamp normalization, and deterministic JSON serialization.
- `redaction.py`: Recursive secret scrubber redacting API keys (`sk-...`, `agk_...`), Bearer tokens, `Authorization`/cookie headers, passwords, and sensitive keys (`api_key`, `token`, `secret`, `password`, `authorization`, `cookie`, `prompt`, `system_prompt`).
- `context.py`: `contextvars`-based propagation for `execution_id`, `trace_id`, `span_id`, `parent_span_id`, `step_id`, and monotonic `sequence_number` across sync and `async` calls.
- `batching.py`: Bounded `collections.deque(maxlen=...)` queue with configurable `max_batch_size`, `flush_interval_seconds`, and drop-oldest backpressure accounting so agent execution never blocks indefinitely.
- `transport.py` / `retry.py`: `httpx`-based HTTP transport with connection/read timeouts, bounded exponential backoff + jitter on transient 5xx/network errors, and delivery metrics (`events_sent`, `events_dropped`, `delivery_failures`).
- `client.py` / `instrumentation.py` / `decorators.py` / `tool_wrapper.py`: `AgentObserver`, `ExecutionContext`, `StepContext`, `@observe_step`, `@observe_tool`, `track_retry` supporting both sync `with` and async `async with` workflows.
- `adapters/`: `BaseFrameworkAdapter`, `GenericAgentAdapter`, and documented `LangGraphAdapterInterface` (deferred runtime integration until `langgraph` is installed).

---

## 5. Security Boundaries & Authentication Distinction

| Identity Plane | Mechanism | Allowed Operations | Forbidden Operations |
|---|---|---|---|
| **Human Users** | Argon2id + Bearer JWT + HttpOnly refresh cookie | Dashboard, RBAC-gated reads, proposal creation/approval, user admin | Cannot bypass separation of duties |
| **Agent Processes** | `X-Agent-Key` / `Authorization: Bearer agk_...` -> SHA-256 hash lookup in `agent_credentials` | `POST /api/v1/agent-events` (`agent:events:write`) for **own `agent_id` only** | Cannot approve/execute recovery, manage users, read other agents' data, or spoof `agent_id` |
| **Internal Workers** | Process-local Redis Streams (`telemetry:events`, `telemetry:shadow_checkpoints`) | Consume events, run shadow predictions, run RCA | No autonomous recovery execution |

---

## 6. Data Flow & Persistence Mapping
1. SDK builds `AgentEvent`, scrubs secrets via `redaction.py`, enqueues into bounded batcher, and POSTs to `POST /api/v1/agent-events` with `X-Agent-Key`.
2. Backend authenticates the credential hash (`AgentAuthService`), enforces per-agent Redis/fallback rate limiting, enforces payload/batch limits, and checks `agent_id` ownership (rejecting spoofing with HTTP `403`).
3. `AgentEventIngestionService` atomically records `event_id` in `agent_event_receipts` (`ON CONFLICT DO NOTHING`) to guarantee idempotency.
4. Accepted events map deterministically to:
   - `Execution` (`execution.started` -> `running`, `execution.completed` -> `succeeded`, `execution.failed` -> `failed`, out-of-order terminal status protected).
   - `ExecutionStep` (`step.*` -> normalized `step_type` within the 8 allowed DB values, monotonic `step_number`).
   - `ToolCall` (`tool.*` -> `tool_name`, `latency_ms`, `success`, redacted `arguments`/`response`/`error_message`).
   - `TelemetryEvent` (mapped to valid `TelemetryEventType` + published to `telemetry:events`).
5. When `step.completed` or `step.failed` reaches `step_number >= 2` while the execution is still in flight (`running`), the backend enqueues `early_step_2` on `ShadowStreamProducer` (`telemetry:shadow_checkpoints`) without waiting for `execution.completed`.

---

## 7. Delivery Guarantee & Reliability
- **Delivery Guarantee:** **At-least-once** best-effort delivery from SDK (bounded queue + bounded exponential retry backoff) combined with **idempotent server-side ingestion** via `agent_event_receipts(event_id PK)`.
- **Graceful Degradation:** If the backend is unreachable or returns `5xx`, the SDK logs telemetry delivery failures locally, updates its delivery counters, drops oldest events when the bounded queue is full, and **never blocks or crashes the instrumented agent**.
- **Out-of-Order & Partial Executions:** Step/tool events arriving before `execution.started` lazily materialize an in-flight `Execution` (`status='running'`); late `execution.started` will not overwrite an already finalized (`succeeded`/`failed`) execution.

---

## 8. Implementation Plan
1. Create `packages/agent_observability/` SDK package (event contract, redaction, context propagation, bounded batching, retry HTTP transport, observer API, generic + LangGraph adapter interface).
2. Add Alembic migration `011_agent_credentials_and_event_dedup.py` (`agent_credentials`, `agent_event_receipts`).
3. Implement agent credential lifecycle (`AgentAuthService`, `/api/v1/agents` registration & credential issuance/rotation/revocation) and `POST /api/v1/agent-events` ingestion service + router.
4. Implement deterministic real-agent demonstration script (`scripts/demo_real_agent.py`).
5. Add comprehensive SDK, backend ingestion, integration, and shadow-prediction compatibility tests.

