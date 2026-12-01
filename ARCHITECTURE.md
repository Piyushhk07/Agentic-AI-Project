# Architecture: Agentic AI Failure Prediction & Self-Healing Platform

**Version:** 1.0.0  
**Status:** Revised — Hardware-Aware Update  
**Author:** Principal AI Systems Architect  
**Last Updated:** 2026-11-19 (Revised for GTX 1650 / 8 GB RAM)

---

## Table of Contents

1. [Architectural Decision: Modular Monolith for MVP](#1-architectural-decision-modular-monolith-for-mvp)
2. [High-Level Architecture Narrative](#2-high-level-architecture-narrative)
3. [Logical Components](#3-logical-components)
4. [System Diagrams](#4-system-diagrams)
5. [Data Flow Description](#5-data-flow-description)
6. [Communication Patterns](#6-communication-patterns)
7. [Deployment Architecture](#7-deployment-architecture)
8. [Architectural Decisions Table](#8-architectural-decisions-table)
9. [Trade-Offs](#9-trade-offs)
10. [Technology Stack Reference](#10-technology-stack-reference)
11. [Migration Path: Monolith to Microservices](#11-migration-path-monolith-to-microservices)

---

## 1. Architectural Decision: Modular Monolith for MVP

### 1.1 Decision

The MVP will be implemented as a **Modular Monolith**: a single deployable Python process organized into strict internal module boundaries that map one-to-one with the future microservice decomposition.

### 1.2 Justification

This project is currently developed by a **single developer** (or a very small team). The engineering economics of this constraint make a Modular Monolith the clearly correct choice:

| Factor | Monolith Advantage | Microservices Disadvantage |
|---|---|---|
| **Developer cognitive load** | One codebase, one deployment, one debugger | 10 services × config/deploy/observe overhead |
| **Shared database** | SQLAlchemy models shared across modules; no distributed transactions | Each service needs its own DB or a complex saga pattern |
| **Debugging** | Single Python process; `breakpoint()` works everywhere; full stack traces | Distributed tracing required; logs fragmented across services |
| **In-process function calls** | Module A calls Module B as a function; zero network latency | Module A calls Module B over HTTP/gRPC; adds latency + failure modes |
| **Deployment** | `docker compose up` with one application container | 10 container images to build, version, and orchestrate |
| **Refactoring** | IDE-level refactoring across the whole codebase | Cross-service API contracts are breaking changes |
| **Testing** | Unit and integration tests in one pytest suite | Integration tests require standing up multiple services |

### 1.3 Key Discipline: Enforced Module Boundaries

The monolith earns the "modular" prefix through strict enforcement:

1. **No cross-module direct imports below the service layer.** Each logical component exposes a service interface (`IFailurePredictionService`, `IRootCauseService`, etc.). Other components interact only through these interfaces, never through internal classes.
2. **Shared database, schema-isolated.** All 10 components share the PostgreSQL instance but each owns a distinct schema prefix (`telemetry_*`, `prediction_*`, `recovery_*`). No cross-schema foreign keys.
3. **Async message bus (in-process).** The internal event bus uses Python `asyncio.Queue` with typed event schemas. This is the same contract an external message broker (Redis Streams, Kafka) would satisfy—swapping is a configuration change.
4. **OpenAPI contract-first for all HTTP surfaces.** Even internal service calls are designed as if they were network calls, so extraction requires only: (a) point the HTTP client at a real network address, (b) run the target module as its own process.

### 1.4 Migration Path

See [Section 11](#11-migration-path-monolith-to-microservices) for the explicit extraction sequence.

---

## 2. High-Level Architecture Narrative

The platform functions as a three-pipeline system layered over a shared persistence foundation:

**Pipeline 1 — Telemetry Ingestion (Hot Path):** Agent SDKs push telemetry events over HTTP (OTLP format) to the API Gateway, which routes them to the Telemetry Collection Service. Events are validated, enriched (execution context lookup from Redis), and written to PostgreSQL's partitioned `telemetry.events` table in batches. A copy of each event is published to the internal event bus for downstream consumers. This path must be fast (p99 ≤ 50ms) and loss-resistant (Redis buffer during DB downtime).

**Pipeline 2 — Analysis (Warm Path):** The Observability Service and Failure Prediction Service consume events from the internal bus. Observability computes per-execution running statistics (token counts, node durations, tool error rates) and stores them in Redis for dashboard reads. The Failure Prediction Service extracts a 60-second rolling feature vector, runs it through the loaded prediction model, and updates the execution's health score. When a failure is detected or a failure probability threshold is crossed, the Prediction Service emits a `FailureEvent` to the internal bus. This triggers the Root Cause Analysis Service, which queries telemetry history, matches against the failure pattern library, and produces a `RootCauseReport`. The RCA report triggers the Recovery Orchestration Service, which selects and executes the matching playbook. This pipeline operates within seconds to tens of seconds.

**Pipeline 3 — Recovery & Verification (Warm-to-Cold Path):** The Recovery Orchestration Service executes recovery actions (retry, context injection, restart) by calling the Agent Execution Service, which maintains live execution handles. After recovery, the platform monitors the resumed execution's telemetry for 120 seconds to verify success, then updates the execution status to RECOVERED or RE-FAILED.

**User-Facing Layer:** The Frontend Dashboard consumes the REST API provided by the API Gateway. All reads are served from Redis (hot) or PostgreSQL (cold). There are no WebSocket streams in MVP; the dashboard polls key endpoints every 30 seconds.

**Model Management:** The Model Management Service is a background concern—it stores model artifacts, serves loaded models to the prediction pipeline, and manages the retraining lifecycle. Models are loaded into memory at startup and swapped atomically when promoted.

---

## 3. Logical Components

### 3.1 API Gateway

**Responsibility:** Single entry point for all external traffic (agent SDKs, dashboard, CLI tools). Routes requests to the appropriate internal service module. Handles authentication (API key validation), rate limiting, TLS termination (in production), and request logging.

**Owns:**
- `GET/POST /api/v1/executions/**`
- `POST /telemetry/v1/traces` (OTLP HTTP)
- `GET /api/v1/predictions/**`
- `GET/POST /api/v1/rca/**`
- `GET/POST/PUT /api/v1/playbooks/**`
- `GET/POST /api/v1/models/**`
- `GET /metrics` (Prometheus scrape endpoint)
- `GET /health` (liveness + readiness)

**Tech:** FastAPI application with API router mounting each service's sub-router. API key middleware via FastAPI dependency injection. Prometheus middleware via `prometheus-fastapi-instrumentator`.

**Key Design:** The gateway is a thin router. Zero business logic lives here. Each route handler calls the appropriate service interface and returns the result. This makes the gateway extractable to a real reverse proxy (nginx, Traefik) with minimal application-layer changes.

---

### 3.2 Agent Execution Service

**Responsibility:** Owns the lifecycle of `AgentExecution` records. Creates new execution records when the first telemetry event arrives for an unknown `execution_id`. Updates execution status (RUNNING → SUCCESS/FAILED/STALLED/RECOVERED). Tracks budget consumption. Maintains execution handles for live executions that the Recovery Orchestrator can call to inject state or signals.

**Owns:**
- `AgentExecution` table in PostgreSQL (`executions.agent_executions`)
- `ExecutionHandle` in-memory registry (Redis hash: `exec:{id}:meta`)
- Budget enforcement logic
- Stall detection (async background task checking for executions with no recent telemetry)

**Key Data Structures:**
```python
class AgentExecution(BaseModel):
    execution_id: UUID
    agent_id: str
    run_id: str
    status: ExecutionStatus  # RUNNING | SUCCESS | FAILED | STALLED | LOOPING | BUDGET_EXCEEDED | RECOVERED | RE_FAILED
    started_at: datetime
    ended_at: Optional[datetime]
    total_tokens: int
    total_tool_calls: int
    total_nodes: int
    failure_probability: float
    last_event_at: datetime
    budget_config: BudgetConfig
```

---

### 3.3 Telemetry Collection Service

**Responsibility:** Receives, validates, enriches, and persists raw telemetry events. Performs schema validation (Pydantic). Enriches events with execution context from Redis. Writes to PostgreSQL in batches (up to 500 events per transaction). Publishes enriched events to the internal async event bus. Maintains a Redis write-ahead buffer for PostgreSQL-unavailability resilience.

**Owns:**
- `telemetry.events` table (PostgreSQL, range-partitioned by `timestamp_utc` monthly)
- `telemetry.events:buffer:{execution_id}` (Redis list, WAL buffer)
- OpenTelemetry OTLP/HTTP endpoint (`POST /telemetry/v1/traces`)

**Key Design:** The batch writer runs as a background `asyncio.Task`. Incoming events are added to an in-memory `asyncio.Queue`. The batch writer dequeues up to 500 events, writes them in a single `INSERT ... VALUES (...)` statement, and commits. If PostgreSQL is unreachable, events are redirected to the Redis buffer (LPUSH). A separate reconciliation task (runs every 30 seconds) flushes the Redis buffer to PostgreSQL.

**Telemetry Event Schema:**
```python
class TelemetryEvent(BaseModel):
    event_id: UUID = Field(default_factory=uuid4)
    execution_id: UUID
    agent_id: str
    run_id: str
    node_name: str
    event_type: EventType  # ENTER | EXIT | TOOL_CALL | ERROR | CHECKPOINT
    timestamp_utc: datetime
    duration_ms: Optional[float]
    token_usage: Optional[TokenUsage]  # prompt_tokens, completion_tokens, total_tokens
    tool_name: Optional[str]
    tool_input_hash: Optional[str]
    tool_output_hash: Optional[str]
    error_type: Optional[str]
    error_message: Optional[str]
    state_hash: Optional[str]
    metadata: Dict[str, Any] = {}
```

---

### 3.4 Observability Service

**Responsibility:** Computes per-execution and per-agent running statistics from the telemetry event stream. Maintains real-time dashboards-ready aggregations in Redis. Detects rule-based anomalies (token spikes, stalls, loops) synchronously as events arrive. Provides the query API for the dashboard's execution history views and time-series charts.

**Owns:**
- Redis keys: `obs:{execution_id}:stats`, `obs:{agent_id}:baseline:{node_name}`, `obs:anomalies:{execution_id}`
- `observability.anomaly_events` table (PostgreSQL, for historical anomaly queries)
- Baseline statistics (rolling 7-day per-node means/stddevs per agent_id, stored in PostgreSQL and cached in Redis)

**Rule-Based Anomaly Detectors (stateless, applied per-event):**
- `TokenSpikeDetector`: flags if `event.token_usage.total_tokens > baseline_mean + 3 * baseline_stddev`
- `LoopDetector`: flags if `(tool_name, tool_input_hash)` appears ≥ 3 times in execution history
- `StateOscillationDetector`: flags if `state_hash` appears in the last 5 state hashes for the execution
- `StallDetector`: background async task, fires every 10 seconds, flags executions with `last_event_at < now() - stall_timeout`

---

### 3.5 Failure Prediction Service

**Responsibility:** Operates the ML-based failure prediction pipeline. Extracts feature vectors from the rolling 60-second telemetry window for each active execution. Loads and serves the production prediction model (XGBoost in MVP). Computes failure probability scores. Emits `FailureRiskEvent` when score exceeds threshold. Manages model loading and atomic swaps.

**Owns:**
- Feature extraction logic (60-second rolling window queries from Redis aggregations)
- Production model reference (loaded at startup from Model Management Service)
- `prediction.failure_scores` table (time-series of scores per execution, for audit and research)

**Feature Vector (v1):**
```
[
  tokens_per_node_mean_60s,       # mean tokens per node in last 60s
  tokens_per_node_stddev_60s,     # stddev of tokens per node in last 60s
  tokens_per_node_zscore,         # z-score vs agent historical baseline
  tool_error_rate_60s,            # tool calls that errored / total tool calls in last 60s
  inter_event_delay_p95_60s,      # p95 of delays between consecutive events in last 60s
  loop_detection_score,           # 0.0–1.0 from LoopDetector
  state_oscillation_score,        # 0.0–1.0 from StateOscillationDetector
  budget_token_utilization,       # tokens_used / budget_tokens (0.0–1.0)
  budget_time_utilization,        # elapsed_ms / budget_duration_ms (0.0–1.0)
  budget_tool_call_utilization,   # tool_calls / budget_max_tool_calls (0.0–1.0)
  node_count_60s,                 # number of nodes executed in last 60s
  unique_tool_names_60s,          # number of distinct tools called in last 60s
  consecutive_error_count,        # run-length of consecutive error events
  time_since_last_checkpoint_s    # seconds since last CHECKPOINT event
]
```

**Prediction Loop:** An `asyncio` background task runs every 10 seconds. For each active execution (from Redis `active_executions` set), it queries the feature vector, runs `model.predict_proba(features)`, stores the score, and emits a `FailureRiskEvent` if score ≥ threshold.

---

### 3.6 Root Cause Analysis Service

**Responsibility:** Given a failure event (from the internal bus or via API), retrieves execution telemetry context, classifies the failure using the taxonomy, matches against the pattern library, and produces a structured `RootCauseReport`. Optionally dispatches an async LLM narrative generation task.

**Owns:**
- `rca.root_cause_reports` table
- `rca.failure_patterns` table (failure taxonomy pattern library with feature fingerprints)
- `rca.pattern_embeddings` (pgvector column, for semantic similarity search — **justified** because the pattern library is the core of RCA accuracy and similarity search is structurally the right operation)
- LLM client (Ollama HTTP client wrapping `qwen2.5:1.5b-instruct-q4_K_M`; context window capped at 2048 tokens; one concurrent request; structured JSON output enforced via Ollama `format` parameter)

**RCA Pipeline (async, triggered by FailureEvent):**
```
1. Fetch last 50 telemetry events for execution_id  [PostgreSQL, indexed]
2. Compute execution resource summary               [from Redis obs stats]
3. Extract RCA feature fingerprint                  [rule-based, 20 features]
4. Classify failure type                            [decision-tree rule set]
5. Query similar past failures                      [pgvector cosine similarity, top-3]
6. Assemble causal chain                            [ordered contributing factor list]
7. Select recommended remediations                  [from failure type → remediation map]
8. Write RootCauseReport to PostgreSQL              [structured, machine-readable]
9. Dispatch LLM narrative task (async, non-blocking)[Ollama, updates report when done]
```

**RootCauseReport Schema:**
```python
class RootCauseReport(BaseModel):
    report_id: UUID
    execution_id: UUID
    generated_at: datetime
    failure_type: FailureType
    confidence: float               # 0.0–1.0
    evidence_events: List[UUID]     # telemetry event IDs that constitute evidence
    causal_chain: List[CausalFactor]  # ordered, most distal first
    similar_past_failures: List[SimilarFailure]  # top-3 by vector similarity
    recommended_remediations: List[RemediationAction]  # ordered by priority
    llm_narrative: Optional[str]    # populated async
    llm_narrative_ready: bool
```

---

### 3.7 Recovery Orchestration Service

**Responsibility:** Selects and executes recovery playbooks in response to `RootCauseReport` events. Manages the `RecoveryPlaybook` registry. Verifies recovery success. Updates execution status. Logs all recovery actions for auditability.

**Owns:**
- `recovery.playbooks` table (playbook definitions: trigger conditions, action steps, pre/post conditions)
- `recovery.recovery_actions` table (audit log of every action executed)
- `recovery.action_executors` (strategy pattern: one executor class per action type)

**Playbook Selection Logic:**
```
1. Query active playbooks ordered by priority DESC
2. For each playbook, evaluate trigger condition against RootCauseReport fields
3. Select the first matching playbook with confidence >= playbook.confidence_threshold
4. If no match: emit ESCALATE_TO_HUMAN action with no-playbook-matched reason
```

**Built-in Action Executors:**

| Action | Implementation |
|---|---|
| `RETRY_FROM_CHECKPOINT` | Retrieve last CHECKPOINT event's state; call Agent Execution Service to restart with that state |
| `INJECT_CONTEXT` | Retrieve active ExecutionHandle from Redis; call handle's `inject_message()` method to prepend corrective instruction to agent state |
| `KILL_AND_RESTART` | Send SIGTERM to execution handle; wait 5s; create new execution with original parameters + corrective config |
| `SKIP_TOOL_CALL` | Inject a synthetic tool response (cached/default value) into the agent's pending tool call slot |
| `WAIT` | Sleep for specified duration before proceeding to next action |
| `ESCALATE_TO_HUMAN` | Write to `alerts.pending` queue; Notification Service picks up and dispatches via Slack/PagerDuty/Email |

**Verification Loop:** After the final recovery action, the service subscribes to telemetry events for the execution for 120 seconds. If no new failure events occur and the execution reaches SUCCESS, status is set to RECOVERED. If a failure event occurs within 120 seconds, status is set to RE_FAILED and ESCALATE_TO_HUMAN is triggered.

---

### 3.8 Model Management Service

**Responsibility:** Version-controls all ML model artifacts. Loads models into memory and serves them to the Failure Prediction Service. Manages model lifecycle (STAGED → SHADOW → PRODUCTION → ARCHIVED). Triggers background retraining jobs.

**Owns:**
- `models.model_registry` table (model metadata: version, artifact path, feature schema hash, evaluation metrics, status, promoted_at)
- Model artifact files (stored on local filesystem in `/data/models/{model_id}/`)
- Retraining scheduler (checks label accumulation count daily)
- Shadow mode engine (runs SHADOW models in parallel, logs but does not act on predictions)

**Model Artifact Format:**
```
/data/models/{model_id}/
  manifest.json        # metadata: id, version, feature_schema_version, created_at
  model.joblib         # serialized scikit-learn/XGBoost model (joblib)
  feature_schema.json  # exact feature vector definition (guards against schema drift)
  eval_metrics.json    # precision, recall, F1, AUC on validation set
```

**Atomic Model Swap:** When a model is promoted to PRODUCTION, the Prediction Service receives a `ModelSwappedEvent`. It loads the new model artifact into a new object, then atomically replaces the reference (`self._model = new_model`). Python's GIL ensures this reference swap is atomic. No prediction requests are dropped.

---

### 3.9 Database Layer

**Responsibility:** Provides durable persistence for all platform state. The database layer is not a "service" in the runtime sense—it is a PostgreSQL instance and a Redis instance, accessed by all other components through a shared `DatabaseSession` and `RedisClient` abstraction.

**PostgreSQL Schemas:**

| Schema | Tables | Purpose |
|---|---|---|
| `executions` | `agent_executions`, `execution_budget_configs` | Agent execution lifecycle |
| `telemetry` | `events` (partitioned), `events_y2026m11` ... | Raw telemetry event storage |
| `observability` | `anomaly_events`, `agent_baselines` | Anomaly records and baselines |
| `prediction` | `failure_scores`, `feature_vectors` | ML prediction history |
| `rca` | `root_cause_reports`, `failure_patterns`, `pattern_embeddings` | RCA results and pattern library |
| `recovery` | `playbooks`, `playbook_steps`, `recovery_actions` | Playbook registry and audit log |
| `models` | `model_registry` | ML model version control |
| `auth` | `api_keys` | Authentication |
| `alerts` | `alert_rules`, `notification_configs`, `alert_history` | Alert configuration and history |

**Key PostgreSQL Design Decisions:**
- `telemetry.events` is **range-partitioned** by `timestamp_utc` (monthly partitions). This enables partition pruning on date-range queries (the dominant query pattern) and facilitates data archival (drop old partitions without table locks).
- **Indexes:** `(execution_id, timestamp_utc)` B-tree on `telemetry.events`; `(agent_id, timestamp_utc)` for baseline queries; GiST index on `rca.pattern_embeddings` (pgvector).
- **pgvector justification:** The failure pattern library is a small corpus (< 10,000 vectors) of high-dimensional feature fingerprints. Semantic similarity search ("find the 3 most similar past failures") is the precise use case pgvector was designed for. The alternative (brute-force Python cosine similarity) doesn't scale and duplicates what pgvector already does correctly.

**Redis Data Structures:**

| Key Pattern | Type | TTL | Purpose |
|---|---|---|---|
| `exec:{id}:meta` | Hash | 24h | Live execution metadata |
| `exec:{id}:handle` | String | 24h | Serialized execution handle reference |
| `active_executions` | Set | — | Set of currently active execution IDs |
| `obs:{id}:stats` | Hash | 24h | Running observability stats per execution |
| `obs:{agent_id}:baseline:{node}` | Hash | 7d | Per-node baseline stats per agent |
| `obs:anomalies:{id}` | List | 24h | Recent anomaly events for execution |
| `telemetry:buffer:{id}` | List | 5m | WAL buffer for PostgreSQL-unavailable events |
| `model:current` | String | — | Current production model ID |
| `prediction:{id}:score` | String | 24h | Latest failure probability score |
| `alerts:pending` | List | — | Alert dispatch queue |

---

### 3.10 Frontend Dashboard

**Responsibility:** React SPA providing operational visibility and control. Consumes the platform's REST API. Displays real-time (30-second poll) execution health, historical charts, RCA reports, and playbook management.

**Technology:** React 18, TypeScript 5, Vite 5 (bundler), Tailwind CSS (styling), Recharts (charting), React Query v5 (server state, polling), React Router v6 (routing), Zod (API response validation).

**Key Views:**

| View | Description |
|---|---|
| **Execution List** | Table of active + recent executions with status badge, health gauge, token count, tool call count |
| **Execution Detail** | Timeline of telemetry events (chronological), health score chart (60s rolling), active anomalies |
| **RCA Report Viewer** | Structured report: failure type, confidence, causal chain, evidence events, similar failures, LLM narrative |
| **Agent Analytics** | Per-agent aggregate metrics: failure rate trend, mean duration, token efficiency, top failure types |
| **Playbook Manager** | List of playbooks, enable/disable, edit (MVP: JSON editor; v2: visual builder) |
| **Model Registry** | Model version list, evaluation metrics comparison, shadow mode toggle, promotion button |
| **Alert Configuration** | Alert rule editor, notification channel configuration (Slack webhook, PagerDuty key, SMTP) |

**State Management:** React Query handles all server state (caching, refetching, polling). Zustand for minimal local UI state (selected execution, panel open/close). No Redux.

---

## 4. System Diagrams

### 4.1 Component Architecture (Flowchart)

```mermaid
flowchart TD
    subgraph Agents["AI Agent Layer"]
        AG1["LangGraph Agent"]
        AG2["Custom Agent"]
        SDK["Python SDK\n(agentic-monitor)"]
        AG1 --> SDK
        AG2 --> SDK
    end

    subgraph Platform["Agentic AI Failure Prediction & Self-Healing Platform"]
        subgraph Gateway["API Gateway\n(FastAPI)"]
            GW["Route / Auth / Rate-Limit"]
        end

        subgraph Core["Core Services"]
            AES["Agent Execution\nService"]
            TCS["Telemetry Collection\nService"]
            OBS["Observability\nService"]
            FPS["Failure Prediction\nService"]
            RCA["Root Cause Analysis\nService"]
            ROS["Recovery Orchestration\nService"]
            MMS["Model Management\nService"]
        end

        subgraph Bus["Internal Event Bus\n(asyncio.Queue)"]
            EB[("Event Bus")]
        end

        subgraph Data["Database Layer"]
            PG[("PostgreSQL\n+ pgvector")]
            RD[("Redis")]
        end

        subgraph Notify["Notifications"]
            NS["Notification\nService"]
            SL["Slack"]
            PD["PagerDuty"]
            EM["Email (SMTP)"]
        end
    end

    subgraph UI["User Layer"]
        FE["Frontend Dashboard\n(React / TypeScript)"]
        CLI["CLI / API Client"]
    end

    subgraph External["External"]
        LLM["Ollama LLM\n(local)"]
        GEM["Gemini API\n(optional)"]
    end

    SDK -->|"OTLP HTTP POST\n/telemetry/v1/traces"| GW
    CLI -->|"REST API"| GW
    FE -->|"REST API\n(30s poll)"| GW

    GW --> AES
    GW --> TCS
    GW --> OBS
    GW --> FPS
    GW --> RCA
    GW --> ROS
    GW --> MMS

    TCS -->|"write events"| PG
    TCS -->|"WAL buffer"| RD
    TCS -->|"publish TelemetryEvent"| EB

    AES -->|"read/write execution meta"| PG
    AES -->|"execution handles"| RD

    EB -->|"consume TelemetryEvents"| OBS
    EB -->|"consume TelemetryEvents"| FPS
    EB -->|"consume FailureEvents"| RCA
    EB -->|"consume RCACompleteEvents"| ROS

    OBS -->|"write baselines"| PG
    OBS -->|"write running stats"| RD

    FPS -->|"load model"| MMS
    FPS -->|"read features"| RD
    FPS -->|"write scores"| PG
    FPS -->|"publish FailureRiskEvent"| EB

    RCA -->|"read telemetry"| PG
    RCA -->|"pgvector similarity"| PG
    RCA -->|"write RCA report"| PG
    RCA -->|"LLM narrative"| LLM
    RCA -->|"LLM narrative (opt)"| GEM
    RCA -->|"publish RCACompleteEvent"| EB

    ROS -->|"read/write playbooks"| PG
    ROS -->|"execute recovery"| AES
    ROS -->|"push alert"| NS
    ROS -->|"write audit log"| PG

    MMS -->|"store artifacts"| PG
    MMS -->|"model artifacts"| RD

    NS --> SL
    NS --> PD
    NS --> EM
```

---

### 4.2 Execution Lifecycle Sequence Diagram

```mermaid
sequenceDiagram
    participant Agent as AI Agent + SDK
    participant GW as API Gateway
    participant TCS as Telemetry Collection
    participant AES as Agent Execution Service
    participant OBS as Observability Service
    participant FPS as Failure Prediction Service
    participant RCA as Root Cause Analysis
    participant ROS as Recovery Orchestration
    participant LLM as Ollama LLM
    participant NS as Notification Service

    Agent->>GW: POST /telemetry/v1/traces (batch events)
    GW->>GW: Authenticate API key
    GW->>TCS: forward validated events
    TCS->>TCS: Validate + enrich events
    TCS->>AES: Upsert AgentExecution record
    TCS->>TCS: Batch write to PostgreSQL
    TCS-)OBS: publish TelemetryEvents (async)
    TCS-)FPS: publish TelemetryEvents (async)

    Note over OBS: Every event
    OBS->>OBS: Update running stats in Redis
    OBS->>OBS: Run rule-based anomaly detectors
    OBS-)FPS: publish AnomalyEvent (if anomaly detected)

    Note over FPS: Every 10 seconds
    FPS->>FPS: Extract 60s rolling feature vector
    FPS->>FPS: model.predict_proba(features)
    FPS->>FPS: Store score in Redis + PostgreSQL

    alt Failure probability >= 0.80
        FPS-)RCA: publish FailureRiskEvent
        Note over RCA: Triggered by FailureRiskEvent
        RCA->>RCA: Fetch last 50 telemetry events
        RCA->>RCA: Classify failure type
        RCA->>RCA: pgvector similarity search
        RCA->>RCA: Assemble RootCauseReport (structured)
        RCA->>RCA: Write report to PostgreSQL
        RCA-)LLM: async narrative generation request
        RCA-)ROS: publish RCACompleteEvent

        Note over ROS: Triggered by RCACompleteEvent
        ROS->>ROS: Select matching playbook
        ROS->>AES: Execute recovery action(s)
        AES->>Agent: Inject corrective state / restart
        ROS->>ROS: Write recovery audit log

        loop Verification (120 seconds)
            TCS-)ROS: forward execution events
            ROS->>ROS: Check for re-failure
        end

        alt Execution reaches SUCCESS
            ROS->>AES: Set status = RECOVERED
            ROS-)NS: publish "auto-recovered" alert (info)
            NS->>NS: Send Slack notification
        else Re-failure detected
            ROS->>AES: Set status = RE_FAILED
            ROS-)NS: publish ESCALATE_TO_HUMAN alert
            NS->>NS: Send PagerDuty alert
        end

        LLM-->>RCA: narrative text
        RCA->>RCA: Update RootCauseReport.llm_narrative
    end
```

---

### 4.3 Data Model — Entity Relationship Diagram

```mermaid
erDiagram
    AGENT_EXECUTION {
        uuid execution_id PK
        string agent_id
        string run_id
        string status
        datetime started_at
        datetime ended_at
        int total_tokens
        int total_tool_calls
        float failure_probability
        datetime last_event_at
    }

    TELEMETRY_EVENT {
        uuid event_id PK
        uuid execution_id FK
        string node_name
        string event_type
        datetime timestamp_utc
        float duration_ms
        int prompt_tokens
        int completion_tokens
        string tool_name
        string tool_input_hash
        string error_type
        string state_hash
    }

    ANOMALY_EVENT {
        uuid anomaly_id PK
        uuid execution_id FK
        string anomaly_type
        float severity
        datetime detected_at
        json evidence
    }

    ROOT_CAUSE_REPORT {
        uuid report_id PK
        uuid execution_id FK
        string failure_type
        float confidence
        json causal_chain
        json recommended_remediations
        text llm_narrative
        bool llm_narrative_ready
        datetime generated_at
    }

    RECOVERY_ACTION {
        uuid action_id PK
        uuid report_id FK
        uuid execution_id FK
        string action_type
        json parameters
        string status
        datetime executed_at
        string outcome
    }

    PLAYBOOK {
        uuid playbook_id PK
        string name
        string trigger_condition
        float confidence_threshold
        string status
        json steps
        datetime created_at
    }

    MODEL_REGISTRY {
        uuid model_id PK
        string name
        string version
        string status
        string artifact_path
        json feature_schema
        json eval_metrics
        datetime promoted_at
    }

    AGENT_EXECUTION ||--o{ TELEMETRY_EVENT : "has"
    AGENT_EXECUTION ||--o{ ANOMALY_EVENT : "triggers"
    AGENT_EXECUTION ||--o| ROOT_CAUSE_REPORT : "has"
    ROOT_CAUSE_REPORT ||--o{ RECOVERY_ACTION : "produces"
    PLAYBOOK ||--o{ RECOVERY_ACTION : "governs"
```

---

## 5. Data Flow Description

### 5.1 Telemetry Ingestion Flow (Hot Path)

```
Agent SDK (background thread)
  → batch collect events (up to 100, flush every 500ms)
  → HTTP POST /telemetry/v1/traces (gzip-compressed JSON body)
  → API Gateway (auth check, 1ms overhead)
  → Telemetry Collection Service
      → Pydantic validation (reject malformed events, 400)
      → Enrichment: attach execution context from Redis (1 lookup)
      → Push to in-memory asyncio.Queue
      → Batch writer task: dequeue up to 500 events, INSERT into telemetry.events
      → Publish enriched events to internal Event Bus (asyncio.Queue per subscriber)
  → HTTP 202 Accepted returned to SDK (before DB write completes)
```

**Latency budget:** SDK → Gateway → TCS ack = target ≤ 20ms. DB write happens asynchronously; the SDK is not blocked on it.

### 5.2 Prediction Flow (Warm Path, 10-second heartbeat)

```
Prediction loop task (every 10s, for each active execution):
  → Read 60s stats from Redis obs:{id}:stats (5 hash fields → 1 HGETALL)
  → Compute 14-dimension feature vector (pure Python, < 1ms)
  → model.predict_proba(features) → XGBoost in-memory, < 5ms
  → Write score to Redis prediction:{id}:score (SETEX)
  → Write score to prediction.failure_scores (async PostgreSQL INSERT)
  → If score >= 0.80: publish FailureRiskEvent to Event Bus
```

### 5.3 RCA Flow (Warm Path, event-driven)

```
On FailureRiskEvent received:
  → SELECT last 50 events FROM telemetry.events WHERE execution_id = ? ORDER BY timestamp_utc DESC
  → Compute RCA feature fingerprint (20-dimension vector)
  → SELECT similar patterns using pgvector: ORDER BY embedding <=> $fingerprint LIMIT 3
  → Run failure type decision tree → classify + confidence score
  → Assemble RootCauseReport (pure Python data assembly, < 100ms)
  → INSERT INTO rca.root_cause_reports
  → Publish RCACompleteEvent to Event Bus
  → Fire async LLM task (httpx.AsyncClient → Ollama API, non-blocking)
```

### 5.4 Dashboard Read Flow (Cold-ish Path, 30s poll)

```
Frontend GET /api/v1/executions (paginated list):
  → API Gateway → Agent Execution Service
  → Redis SMEMBERS active_executions → fetch each exec:{id}:meta HGETALL
  → PostgreSQL SELECT for recent completed executions (last 24h, indexed)
  → Merge results, sort, paginate → HTTP 200 JSON

Frontend GET /api/v1/executions/{id}/health:
  → Redis GET prediction:{id}:score (< 1ms)
  → Redis LRANGE obs:anomalies:{id} 0 9 (last 10 anomalies)
  → PostgreSQL SELECT latest RCA report for execution (indexed on execution_id)
  → Assemble response → HTTP 200 JSON
```

---

## 6. Communication Patterns

### 6.1 Synchronous REST (User-Facing)

All user-initiated operations use synchronous HTTP REST:

| Pattern | Used For | Why Sync |
|---|---|---|
| **HTTP POST** (request-response) | Telemetry ingest, playbook trigger, model promotion | Client needs immediate acknowledgment (202/200) |
| **HTTP GET** (request-response) | Dashboard reads, execution queries, RCA report fetch | Client is polling; needs data now |
| **HTTP PUT/PATCH** | Playbook updates, model metadata updates | Mutation confirmation required |

FastAPI's `async def` endpoints are used throughout. All database calls use `asyncpg` (PostgreSQL async driver) and `aioredis`. No blocking calls on the event loop.

### 6.2 Asynchronous Event Bus (Internal Pipeline)

The telemetry-to-prediction-to-RCA-to-recovery pipeline is **fully async and event-driven** internally:

```
TelemetryEvent → [Event Bus] → OBS, FPS (fan-out)
AnomalyEvent   → [Event Bus] → FPS
FailureRiskEvent→ [Event Bus] → RCA
RCACompleteEvent→ [Event Bus] → ROS
AlertEvent     → [Event Bus] → Notification Service
```

**Implementation:** Each subscriber has a dedicated `asyncio.Queue`. The event bus is a simple `EventBus` class with a `publish(event)` method (puts to all subscriber queues) and a `subscribe(event_type)` method (returns a queue). Each service runs a background `asyncio.Task` consuming its queue.

**Migration path to external message broker:** Replace `asyncio.Queue` with Redis Streams (`XADD` / `XREADGROUP`). The publish/subscribe interface is identical from the service's perspective—only the `EventBus` implementation changes.

### 6.3 LLM Integration (Fire-and-Forget)

LLM narrative generation is **fire-and-forget async**:
- RCA service dispatches an `httpx.AsyncClient` POST to Ollama's `/api/generate` endpoint.
- The task runs in the background; on completion it updates `rca.root_cause_reports.llm_narrative` and sets `llm_narrative_ready = True`.
- Dashboard polls `llm_narrative_ready`; when true, it renders the narrative in the report viewer.

This pattern ensures RCA structured reports are delivered in < 15 seconds even if LLM generation takes 60+ seconds.

---

## 7. Deployment Architecture

### 7.1 Docker Compose (Local / Staging)

All services run in Docker containers orchestrated by Docker Compose. The backend application container runs the single Modular Monolith FastAPI process.

```yaml
# Logical service breakdown (from docker-compose.yml)
# Hardware context: GTX 1650 (4 GB VRAM), 8 GB RAM, Windows host
# Ollama runs as a Windows HOST process — NOT in Docker — for reliable GPU access on GTX 1650.
# Total Docker container RAM budget: ~1.3 GB (leaves room for OS, IDE, Ollama host process)
services:
  postgres:
    image: pgvector/pgvector:pg16
    volumes: [pgdata:/var/lib/postgresql/data]
    environment: [POSTGRES_DB, POSTGRES_USER, POSTGRES_PASSWORD]
    healthcheck: pg_isready
    deploy:
      resources:
        limits:
          memory: 384M   # Tuned: shared_buffers=128MB, work_mem=4MB, max_connections=20

  redis:
    image: redis:7-alpine
    command: redis-server --maxmemory 128mb --maxmemory-policy allkeys-lru
    volumes: [redisdata:/data]
    deploy:
      resources:
        limits:
          memory: 160M   # 128MB data + 32MB overhead

  # NOTE: Ollama is intentionally NOT defined here.
  # Run Ollama as: `ollama serve` on Windows host.
  # Backend connects to it at http://host.docker.internal:11434
  # This avoids Docker↔GPU passthrough issues on Windows GTX 1650.

  backend:
    build: ./docker/Dockerfile.backend
    depends_on: [postgres, redis]
    environment:
      DATABASE_URL: postgresql+asyncpg://...
      REDIS_URL: redis://redis:6379
      OLLAMA_BASE_URL: http://host.docker.internal:11434   # Ollama on Windows host
      OLLAMA_RCA_MODEL: qwen2.5:1.5b-instruct-q4_K_M
      OLLAMA_CONTEXT_LENGTH: "2048"
      PLATFORM_SECRET_KEY: ${PLATFORM_SECRET_KEY}
    ports: ["8000:8000"]
    volumes: [./data/models:/data/models]
    restart: unless-stopped
    deploy:
      resources:
        limits:
          memory: 512M

  frontend:
    build: ./docker/Dockerfile.frontend
    depends_on: [backend]
    ports: ["3000:80"]   # Vite build served by nginx in container
    environment:
      VITE_API_BASE_URL: http://localhost:8000
    deploy:
      resources:
        limits:
          memory: 256M
    profiles: ["full"]   # Only starts with: docker compose --profile full up

  prometheus:
    image: prom/prometheus:latest
    volumes: [./infra/prometheus.yml:/etc/prometheus/prometheus.yml]
    ports: ["9090:9090"]
    deploy:
      resources:
        limits:
          memory: 128M
    profiles: ["full"]   # Only starts with: docker compose --profile full up
```

### 7.2 Directory Structure

```
rag project/
├── backend/
│   ├── Dockerfile
│   ├── pyproject.toml          # Poetry / uv managed dependencies
│   ├── alembic/                # Database migrations
│   ├── app/
│   │   ├── main.py             # FastAPI app factory, router mounts, lifespan
│   │   ├── core/
│   │   │   ├── config.py       # Pydantic Settings
│   │   │   ├── database.py     # AsyncSession factory, Redis client
│   │   │   ├── event_bus.py    # Internal async event bus
│   │   │   └── security.py     # API key hashing + validation
│   │   ├── services/
│   │   │   ├── gateway/        # Route handlers (thin)
│   │   │   ├── execution/      # Agent Execution Service
│   │   │   ├── telemetry/      # Telemetry Collection Service
│   │   │   ├── observability/  # Observability Service
│   │   │   ├── prediction/     # Failure Prediction Service
│   │   │   ├── rca/            # Root Cause Analysis Service
│   │   │   ├── recovery/       # Recovery Orchestration Service
│   │   │   └── model_mgmt/     # Model Management Service
│   │   └── models/             # SQLAlchemy ORM models (shared)
│   └── tests/
│       ├── unit/
│       ├── integration/
│       └── harness/            # SimulatedAgentHarness
├── frontend/
│   ├── Dockerfile
│   ├── package.json
│   ├── vite.config.ts
│   └── src/
│       ├── components/
│       ├── pages/
│       ├── api/                # React Query hooks + Zod schemas
│       └── store/              # Zustand slices
├── sdk/
│   ├── agentic_monitor/        # Python SDK package
│   │   ├── __init__.py
│   │   ├── monitored_graph.py  # LangGraph MonitoredGraph wrapper
│   │   ├── telemetry_client.py # Background queue + HTTP sender
│   │   └── config.py
│   └── pyproject.toml
├── infra/
│   ├── prometheus.yml
│   └── grafana/
├── docker-compose.yml
├── docker-compose.prod.yml     # Production overrides (TLS, resource limits)
├── PROJECT_SPEC.md
└── ARCHITECTURE.md
```

### 7.3 GitHub Actions CI Pipeline

```yaml
# .github/workflows/ci.yml
jobs:
  backend-test:
    runs-on: ubuntu-latest
    services:
      postgres: { image: pgvector/pgvector:pg16 }
      redis: { image: redis:7-alpine }
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5 (python 3.12)
      - run: pip install uv && uv sync
      - run: uv run pytest --cov=app --cov-report=xml --cov-fail-under=80
      - run: uv run ruff check . && uv run mypy app/

  frontend-test:
    steps:
      - run: npm ci && npm run typecheck && npm run test

  docker-build:
    steps:
      - run: docker compose build
      - run: trivy image --exit-code 1 --severity HIGH,CRITICAL backend:latest
```

---

## 8. Architectural Decisions Table

| # | Decision | Options Considered | Chosen | Rationale |
|---|---|---|---|---|
| AD-01 | **Deployment pattern for MVP** | (a) Microservices, (b) Modular Monolith, (c) Serverless functions | **Modular Monolith** | Single developer, shared DB, in-process debugging, 10x lower operational overhead. Clear module boundaries preserve future extractability. |
| AD-02 | **Internal communication (pipeline)** | (a) HTTP between services, (b) asyncio.Queue event bus, (c) Redis Streams, (d) Kafka | **asyncio.Queue (in-process)** | Zero network overhead, zero infrastructure dependency, identical interface to Redis Streams (migration is a config swap). Kafka/Redis Streams are correct for multi-process; overkill for monolith. |
| AD-03 | **Primary database** | (a) PostgreSQL, (b) MongoDB, (c) TimescaleDB, (d) ClickHouse | **PostgreSQL** | Strong ACID guarantees for execution lifecycle state. Native JSON support for semi-structured telemetry metadata. pgvector extension eliminates the need for a separate vector DB. Mature ecosystem (SQLAlchemy, Alembic, asyncpg). |
| AD-04 | **Vector search** | (a) pgvector (PostgreSQL extension), (b) Pinecone, (c) Chroma, (d) No vector search | **pgvector** | Failure pattern library is small (< 10K vectors). Collocating vectors with relational data avoids a separate infrastructure dependency. Pinecone/Chroma are justified only at millions of vectors or for multi-tenancy. |
| AD-05 | **Hot-path state store** | (a) PostgreSQL only, (b) Redis + PostgreSQL, (c) Memcached + PostgreSQL | **Redis + PostgreSQL** | Active execution metadata and rolling stats must be accessed with sub-millisecond latency. PostgreSQL row locks under high concurrency would create bottlenecks. Redis atomic operations (HINCRBY, SETEX) are perfect for running counters. |
| AD-06 | **Failure prediction model (MVP)** | (a) XGBoost tabular classifier, (b) LSTM sequence model, (c) Rule-based only, (d) Isolation Forest only | **XGBoost + IsolationForest ensemble** | XGBoost is fast to train, interpretable (feature importances), and high-precision on tabular data. IsolationForest handles the cold-start (no labels) anomaly detection. LSTM adds complexity without proven accuracy gain on MVP data volume. |
| AD-07 | **LLM for RCA narratives** | (a) Ollama (local), (b) OpenAI GPT-4, (c) Gemini API, (d) No LLM | **Ollama (local), Gemini optional** | Privacy: telemetry may contain sensitive agent state. Local Ollama with **`qwen2.5:1.5b-instruct-q4_K_M`** (primary, ~900 MB VRAM) fits within the GTX 1650's 4 GB VRAM budget. Context window capped at 2048 tokens. Gemini offered as an opt-in for users who accept external data transfer and want higher narrative quality. `llama3:8b` and `phi3:mini` have been retired from the default recommendation due to VRAM constraints. |
| AD-08 | **Frontend framework** | (a) React + TypeScript, (b) Vue 3, (c) Svelte, (d) Server-side (FastAPI Jinja2) | **React + TypeScript** | Largest ecosystem, strongest TypeScript support, widest hiring pool. React Query v5 handles server state and polling natively. Recharts provides the chart primitives needed (line, bar, pie). |
| AD-09 | **API framework** | (a) FastAPI, (b) Django REST Framework, (c) Flask + extensions | **FastAPI** | Native async (asyncpg, aioredis), Pydantic integration for automatic OpenAPI docs, fastest Python framework for I/O-bound workloads. Lightweight compared to DRF. |
| AD-10 | **Telemetry protocol** | (a) Custom JSON schema, (b) OpenTelemetry OTLP/HTTP, (c) StatsD, (d) Prometheus push | **OpenTelemetry OTLP/HTTP** | OTLP is the emerging industry standard for telemetry. Using it means any OTEL-compatible backend (Jaeger, Grafana Tempo) can receive agent traces without SDK changes. SDK overhead is minimal (HTTP POST). |
| AD-11 | **Model artifact storage** | (a) Local filesystem in Docker volume, (b) S3/GCS, (c) MLflow | **Local filesystem (Docker volume)** | MVP is single-deployment. Docker volumes provide persistence with zero additional infrastructure. S3 is the correct upgrade path for multi-node or cloud deployment. MLflow adds significant complexity without commensurate MVP benefit. |
| AD-12 | **Database schema migrations** | (a) Alembic (auto-generated), (b) Alembic (manual), (c) Django migrations, (d) Flyway | **Alembic (manual review required)** | Alembic integrates natively with SQLAlchemy. Manual review of generated migrations enforces intentional schema changes. Auto-generated migrations are allowed as a starting point but must be reviewed before commit. |

---

## 9. Trade-Offs

### 9.1 Modular Monolith vs Microservices

**What we gain:**
- Developer velocity: a single process to run, debug, and deploy.
- Shared in-memory event bus: zero latency between telemetry ingestion and prediction.
- Shared SQLAlchemy session: cross-service joins without API calls.
- One docker-compose service instead of 10.

**What we trade away:**
- Independent scalability: if the prediction service is CPU-bound, we cannot scale it independently without extracting it.
- Technology heterogeneity: all services must use Python (we cannot write the feature extractor in Go for performance without extraction).
- Blast radius: a bug in one service's background task can crash the whole process.

**Mitigation:** Modular boundaries are enforced by code review and potentially by linting rules (`pylint` import checker). Background tasks are wrapped in `try/except` to prevent cascade failures. The extraction path is documented (Section 11).

### 9.2 asyncio.Queue vs Redis Streams for Event Bus

**What we gain:**
- Zero network overhead (function call vs. HTTP round-trip).
- No Redis dependency on the critical path.
- Simple debugging (all in one process, single traceback).

**What we trade away:**
- In-process event bus is not durable: if the process crashes, in-flight events are lost.
- Cannot scale to multiple processes without changing the bus.

**Mitigation:** Telemetry events are written to PostgreSQL before being published to the bus. If the bus loses an in-flight event, the event is still in the DB—the prediction/RCA services can replay from PostgreSQL. The loss window is bounded to the in-memory queue depth (configurable, default 10,000 events).

### 9.3 XGBoost vs Deep Learning for Failure Prediction

**What we gain:**
- Fast training (minutes, not hours).
- Interpretable feature importances (critical for SRE trust).
- Low inference latency (< 5ms per prediction, in-memory).
- Low memory footprint (< 50MB model artifact).

**What we trade away:**
- Cannot learn temporal patterns from event sequences (XGBoost sees a feature vector, not the raw sequence).
- Lower recall on novel failure modes that don't match the feature set.

**Mitigation:** IsolationForest handles anomaly detection (novel failures). The feature vector is carefully engineered to capture temporal structure (rolling stats, consecutive error counts). PyTorch LSTM is in the roadmap (v2.0) once the data volume justifies it.

### 9.4 Polling Dashboard vs WebSocket Streaming

**What we gain:**
- Simple implementation: React Query `refetchInterval: 30000`.
- Stateless API: no connection state to manage.
- Works behind any proxy or load balancer without special configuration.

**What we trade away:**
- 30-second data freshness delay on dashboard. An SRE watching an active incident sees stale data.
- Unnecessary API calls when no executions are active.

**Mitigation:** The 30-second interval is configurable per-view. The `/health` endpoint for active execution detail view polls every 10 seconds. Full WebSocket streaming is in the v2.0 roadmap.

### 9.5 Local Ollama vs Cloud LLM for RCA Narratives

**What we gain:**
- Privacy: telemetry data (which may contain agent state including sensitive information) never leaves the network.
- No API cost per RCA report.
- No external dependency for core functionality.

**What we trade away:**
- Narrative quality is lower than GPT-4 or Gemini 1.5 Pro.
- Local inference requires careful hardware sizing (Qwen2.5 1.5B fits within 4GB VRAM on GTX 1650; CPU fallback is ~8–15 tok/s).
- Requires a machine with sufficient RAM/VRAM discipline (quantized 1.5B/3B models, 2048 context window cap).

**Mitigation:** LLM narrative is non-blocking and supplementary—the structured RCA report is delivered immediately without waiting for the narrative. Gemini API is offered as an opt-in configuration for users who accept the trade-off.

---

## 10. Technology Stack Reference

| Layer | Technology | Version | Justification |
|---|---|---|---|
| **Backend language** | Python | 3.12 | Async support, ML ecosystem, LangGraph native |
| **API framework** | FastAPI | 0.115+ | Async, Pydantic-native, OpenAPI auto-docs |
| **Data validation** | Pydantic | 2.x | FastAPI integration, performance, strict type checking |
| **Orchestration** | LangGraph | 0.2+ | Graph-based agent orchestration with built-in state management |
| **ML — gradient boosting** | XGBoost | 2.x | Fast tabular classification, interpretable |
| **ML — anomaly detection** | scikit-learn | 1.5+ | IsolationForest, StandardScaler, pipeline utilities |
| **ML — deep learning (v2+)** | PyTorch | 2.x | LSTM sequence model for temporal failure patterns |
| **LLM — local** | Ollama | latest | Privacy-first local inference (`qwen2.5:1.5b-instruct-q4_K_M`, ~900MB VRAM) |
| **LLM — cloud (optional)** | Gemini API | 1.5+ | Higher quality narratives when privacy allows |
| **Primary DB** | PostgreSQL | 16 | ACID, JSON, range partitioning |
| **Vector extension** | pgvector | 0.7+ | Failure pattern similarity search |
| **Cache / hot state** | Redis | 7 | Sub-ms reads, atomic counters, LRU eviction |
| **Async PG driver** | asyncpg | 0.29+ | High-performance async PostgreSQL |
| **ORM** | SQLAlchemy | 2.x | Async session, Alembic migration integration |
| **DB migrations** | Alembic | 1.13+ | SQLAlchemy-native migration management |
| **HTTP client** | httpx | 0.27+ | Async HTTP for SDK → platform and LLM calls |
| **Frontend framework** | React | 18 | Component model, ecosystem, TypeScript support |
| **Frontend language** | TypeScript | 5.x | End-to-end type safety with Zod schema validation |
| **Build tool** | Vite | 5.x | Fast HMR in dev, optimized production build |
| **Styling** | Tailwind CSS | 3.x | Utility-first, no runtime overhead |
| **Charting** | Recharts | 2.x | React-native charts, Recharts has area/line/bar/pie |
| **Server state** | React Query | 5.x | Polling, caching, background refetch |
| **Infra** | Docker + Docker Compose | 24+ / 2.x | Reproducible environments |
| **CI/CD** | GitHub Actions | — | Native GitHub integration, free for public repos |
| **Testing** | Pytest + httpx | 8.x | Async test support, `httpx.AsyncClient` for API tests |
| **Observability** | OpenTelemetry + Prometheus | — | Industry-standard instrumentation |
| **Linting** | Ruff + mypy | — | Fast linting, strict type checking |

---

## 11. Migration Path: Monolith to Microservices

When the platform reaches production scale (concurrent executions > 1,000, team size > 5 engineers), individual services should be extracted in this order:

```mermaid
flowchart LR
    M1["Phase 1\nExtract Telemetry\nCollection Service\n\nReason: Highest traffic,\nindependent write path\nMigrate: asyncio.Queue\n→ Redis Streams"]
    M2["Phase 2\nExtract Failure\nPrediction Service\n\nReason: CPU-bound ML,\nneeds independent scaling\nMigrate: in-process\n→ gRPC"]
    M3["Phase 3\nExtract Frontend\nas Static CDN\n\nReason: Independent\ndeployment cycle\nMigrate: Docker → CDN"]
    M4["Phase 4\nExtract RCA + Recovery\nas Workflow Service\n\nReason: Long-running async\njobs benefit from\nseparate scaling"]
    M5["Phase 5\nRemaining services\nper team ownership\n\nReason: Org boundaries\nalign with service\nboundaries"]

    M1 --> M2 --> M3 --> M4 --> M5
```

**Extraction Checklist per Service:**
1. Identify all in-process callers of the service's interface.
2. Replace in-process calls with HTTP client calls (interface unchanged).
3. Replace `asyncio.Queue` subscriptions with Redis Streams consumer groups.
4. Add Kubernetes `Deployment` + `Service` manifest for the extracted service.
5. Update CI to build and push independent Docker images.
6. Deploy the extracted service and run the full integration test suite.
7. Remove the service module from the monolith.

---

*This architecture document should be treated as a living document. Update it with every significant architectural decision. All decisions in Section 8 must be recorded before implementation begins.*
