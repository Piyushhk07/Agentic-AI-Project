# ROADMAP — Agentic AI Failure Prediction & Self-Healing Platform

## Development Philosophy

**MVP-first. Vertical slices. Every phase must be demo-able.**

This project is built by a single developer under interview-portfolio time pressure. The architecture is a modular monolith — all components share a codebase and database but are organized behind clean internal boundaries. This keeps cognitive overhead low, makes debugging straightforward, and avoids the distributed-systems complexity of microservices until there is a proven reason to pay that cost.

**Vertical slices** mean each phase delivers a complete, running capability from database → backend → API → (optionally) UI — not a pile of unconnected components. At the end of every phase you can spin up Docker Compose, run a script, and show someone something real.

**Guiding principles:**
1. **Working > Complete** — a running demo beats perfect code every time.
2. **Testable checkpoints** — every milestone has a concrete definition of done that can be verified with a script or curl command, not by reading source.
3. **ML honesty** — models are only as good as their training data; synthetic data is a crutch that must be acknowledged and mitigated.
4. **Safety first in recovery** — no autonomous action without a circuit breaker; prefer doing nothing over cascading.
5. **Research extension by design** — advanced features (online learning, multi-agent coordination) are designed in from the start as opt-in extensions, not bolt-ons.

---

## Phase Overview

| Phase | Name | Weeks | Key Deliverable |
|-------|------|-------|-----------------|
| 1 | Foundation | 1–4 | Agent produces telemetry → stored → queryable |
| 2 | Observability + ML | 5–9 | Failure probability prediction with >70% F1 |
| 3 | RCA + Recovery | 10–14 | Detect → Diagnose → Recover → Verify |
| 4 | Dashboard + Hardening | 15–18 | Production-ready platform with professional UI |

---

## Phase 1 — Foundation (Weeks 1–4)

### Goal
Stand up the entire vertical skeleton: monorepo, containers, schema, API, and a simulated agent that generates realistic telemetry. By the end of Week 4, you can run `docker compose up`, trigger a simulated agent execution, and query its telemetry via API.

### Scope

**Infrastructure**
- Monorepo directory layout: `backend/`, `frontend/`, `ml/`, `infra/`, `scripts/`, `tests/`
- `docker-compose.yml` defining: `api` (512 MB limit), `postgres` (384 MB limit), `redis` (160 MB limit) — total Docker budget ≈ 1.1 GB to fit within 8 GB RAM
- **Ollama runs as a Windows host process** (`ollama serve`) — NOT in Docker — to reliably access GTX 1650 GPU. Backend connects via `http://host.docker.internal:11434`
- Docker Compose profiles: `--profile core` (postgres + redis + backend only) for minimal startup; `--profile full` adds frontend + prometheus
- Environment configuration via `.env` + Pydantic `BaseSettings`
- `Makefile` with targets: `up`, `down`, `migrate`, `test`, `seed`, `ollama-check` (validates GPU offloading)

**Database**
- Alembic migrations for the full schema (all 10 tables from `DATABASE_SCHEMA.md`)
- Seed script: 3 agent types × 100 executions × ~10 steps/execution
- PostgreSQL tuning: `work_mem`, `shared_buffers`, appropriate indexes on `execution_id`, `created_at`, `agent_id`

**FastAPI Skeleton**
- Router structure mirroring logical components: `/agents`, `/executions`, `/telemetry`, `/health`
- Pydantic request/response models for every endpoint
- Async SQLAlchemy session factory
- Middleware: request ID injection, structured logging (JSON), CORS

**Agent Simulation Framework**
- `AgentSimulator` class: configurable step count, tool call patterns, error injection probability
- Three agent archetypes: `research_agent` (web search + summarize), `code_agent` (file ops + test run), `qa_agent` (validation loops)
- Simulation produces realistic execution traces: variable step latencies (log-normal distribution), realistic tool call sequences, correlated failures (one slow tool → downstream timeout)

**Synthetic Telemetry Generation**
- `TelemetryEmitter`: publishes `telemetry_events` rows via Redis Streams (async, non-blocking to agent loop)
- Event types: `step_started`, `step_completed`, `tool_call_made`, `tool_call_response`, `error_raised`, `execution_completed`
- Each event carries: `execution_id`, `timestamp`, `severity`, `payload` (JSONB)
- Latency metrics injected: `latency_ms` per step, per tool call
- 20% of simulated executions inject a failure (randomized failure type from 10 categories)

**Health API**
- `GET /health` — service liveness (200 if DB + Redis reachable)
- `GET /health/db` — DB round-trip latency
- `GET /health/metrics` — Prometheus-format exposition (execution count, event count, error rate)

### Task Breakdown

| Task | Owner Component | Est. Days | Dependencies | Risk |
|------|----------------|-----------|--------------|------|
| Monorepo scaffold + Docker Compose | Infra | 1 | — | Low |
| Postgres + Redis containers, volumes | Infra | 0.5 | Monorepo | Low |
| Alembic base migration (all 10 tables) | DB Layer | 2 | Docker Compose | Medium — schema changes are expensive later |
| FastAPI app factory + routers skeleton | API Gateway | 1.5 | DB migration | Low |
| Pydantic models for all entities | API Gateway | 1 | Schema | Low |
| Async SQLAlchemy session + CRUD base | DB Layer | 1 | FastAPI | Low |
| AgentSimulator class (3 archetypes) | Agent Exec | 2 | CRUD base | Medium — realism of simulation matters |
| TelemetryEmitter → Redis Streams | Telemetry | 1.5 | AgentSimulator | Medium |
| Redis Stream consumer → Postgres writer | Telemetry | 1.5 | Emitter | Medium |
| Seed script (500 executions baseline) | Scripts | 1 | Simulator | Low |
| Health + Prometheus endpoints | API Gateway | 0.5 | FastAPI | Low |
| Unit tests: simulator, CRUD, API | Tests | 2 | All above | Low |
| Phase 1 integration smoke test | Tests | 0.5 | All above | Low |

**Total estimated: ~16 days → fits 4-week sprint with buffer**

### Deliverable
Running `make up && make seed` produces 500 simulated executions, stored in Postgres, queryable via:
```
GET /executions?agent_type=research_agent&status=failed&limit=20
GET /executions/{id}/telemetry
GET /health/metrics
```

### Definition of Done
- [ ] `docker compose up` starts all services without manual intervention
- [ ] `make seed` completes without error; Postgres contains ≥500 executions and ≥5000 telemetry events
- [ ] `GET /executions` returns paginated results with correct schema
- [ ] `GET /executions/{id}/telemetry` returns all events for an execution in timestamp order
- [ ] 20% ± 3% of seeded executions have `status=failed`
- [ ] `GET /health` returns 200 within 100ms on a cold-start container
- [ ] All 10 Alembic migrations apply and roll back cleanly
- [ ] Unit test suite passes: `pytest tests/unit/ -v` with ≥80% coverage on simulator and CRUD modules
- [ ] No hardcoded secrets; all config via `.env`

### Milestone Demo Script (Week 4)
```bash
docker compose up -d
make migrate
make seed
# Show: agent simulation running, events streaming
curl localhost:8000/executions?status=failed | python -m json.tool
curl localhost:8000/health/metrics
# Narrative: "Here's a failed execution. Here's every telemetry event it produced."
```

---

## Phase 2 — Observability + ML (Weeks 5–9)

### Goal
Build the telemetry pipeline with OpenTelemetry, train two ML models (Isolation Forest for anomaly detection, XGBoost for failure prediction), expose a prediction API, and explain predictions with SHAP. By the end of Week 9, you can query a running execution and get a failure probability score with a human-readable explanation.

### Scope

**OpenTelemetry Integration**
- Instrument `AgentSimulator` with OTel SDK: spans for each step, tool call, and execution lifecycle
- OTel Collector sidecar in Docker Compose: receives OTLP, exports to Prometheus + Postgres
- Custom OTel exporter: writes span data to `telemetry_events` table (preserves trace/span IDs)
- Prometheus metrics: `agent_execution_duration_seconds`, `tool_call_latency_seconds`, `failure_rate_gauge`, `prediction_latency_seconds`

**Telemetry Pipeline**
- Redis Streams consumer group: `telemetry-pipeline` with `feature-extractor` and `event-store` consumers
- Feature extraction worker: aggregates raw events into feature vectors per execution (sliding window)
- Feature vector schema (22 features): `step_count`, `tool_call_count`, `unique_tools_used`, `max_latency_ms`, `p99_latency_ms`, `error_count`, `retry_count`, `time_since_last_success`, `avg_step_duration`, `tool_diversity_score`, `consecutive_failures`, `context_token_count`, `execution_duration_so_far`, `failure_type_last_step`, `hour_of_day`, `day_of_week`, `agent_type_encoded`, `task_complexity_score`, `external_api_call_count`, `cache_hit_rate`, `memory_pressure_indicator`, `rate_limit_encounters`
- Features persisted to Redis cache (TTL 1h) for fast inference

**Isolation Forest (Anomaly Detection — Baseline ML)**
- Trained on healthy execution feature vectors from Phase 1 seed data
- Contamination parameter tuned on 10% held-out anomalous executions
- Output: `anomaly_score` (continuous, -1 to 1 range normalized to 0–1)
- Threshold sweep: find threshold that maximizes F1 on validation set
- Serialized with joblib; versioned in `model_versions` table

**XGBoost Failure Prediction (Primary ML)**
- Features: 22-feature vector extracted at inference time
- Labels: binary (`will_fail`) + multi-class (`failure_type`, 10 classes)
- Training pipeline: `scripts/train_xgboost.py` — reproducible with fixed seed
- Hyperparameter tuning: Optuna (20 trials, 3-fold time-series CV)
- Class imbalance handling: `scale_pos_weight` + SMOTE on training split only
- Evaluation: F1, ROC-AUC, PR-AUC on time-ordered test split
- Early stopping on validation F1

**SHAP Explainability**
- `shap.TreeExplainer` for XGBoost (fast, exact for tree models)
- Per-prediction: top-5 contributing features with direction and magnitude
- Stored as JSON in `failure_predictions.features_used`
- API response includes `explanation: [{feature, shap_value, direction}]`

**Failure Prediction API**
- `POST /predictions/infer` — given `execution_id`, returns failure probability + explanation
- `GET /predictions/{execution_id}` — retrieve stored prediction history for an execution
- `GET /predictions/model/performance` — current model metrics (F1, AUC on recent window)
- Background task: re-score active executions every 30 seconds

### Task Breakdown

| Task | Owner Component | Est. Days | Dependencies | Risk |
|------|----------------|-----------|--------------|------|
| OTel SDK instrumentation of simulator | Telemetry | 1.5 | Phase 1 | Low |
| OTel Collector Docker Compose service | Infra | 0.5 | OTel SDK | Low |
| OTel → Prometheus exporter config | Observability | 1 | Collector | Low |
| Redis Streams consumer group setup | Telemetry | 1 | Phase 1 Redis | Medium |
| Feature extraction worker (22 features) | ML / Telemetry | 2.5 | Consumer group | High — feature quality determines model quality |
| Feature vector schema + Redis cache | ML | 1 | Feature extractor | Low |
| Isolation Forest training script | ML | 1.5 | Features | Medium |
| Isolation Forest evaluation + threshold | ML | 1 | Training | Medium |
| XGBoost training pipeline (Optuna) | ML | 3 | Features | High |
| SMOTE + imbalance handling | ML | 0.5 | XGBoost | Medium |
| SHAP integration + per-prediction explain | ML | 1.5 | XGBoost | Low |
| Model versioning (joblib + DB record) | Model Mgmt | 1 | Models | Low |
| Prediction API endpoints | API Gateway | 1.5 | Models | Low |
| Background re-scoring task | API Gateway | 1 | Prediction API | Medium |
| ML evaluation report script | Scripts | 1 | Models | Low |
| Phase 2 integration test | Tests | 1.5 | All above | Medium |

**Total estimated: ~21 days → fits 5-week sprint with buffer**

### Deliverable
Given a live (or replayed) execution:
```
POST /predictions/infer {"execution_id": "abc123"}
→ {"failure_probability": 0.84, "risk_category": "HIGH",
   "explanation": [{"feature": "retry_count", "shap_value": 0.31, "direction": "positive"},
                   {"feature": "p99_latency_ms", "shap_value": 0.22, "direction": "positive"}],
   "model_version": "xgb-v1.2"}
```

### Definition of Done
- [ ] OTel spans appear in Prometheus; Grafana (or `/metrics`) shows latency histograms
- [ ] Feature extraction worker processes events within 2s of emission
- [ ] Isolation Forest anomaly scores computed for all seed executions
- [ ] XGBoost achieves **≥0.70 F1** on time-ordered test split (documented in `ml/results/phase2_eval.json`)
- [ ] XGBoost achieves **≥0.80 ROC-AUC** on test split
- [ ] SHAP explanations present in prediction API response for every inference
- [ ] `POST /predictions/infer` responds in **<500ms** p99 (excluding first cold load)
- [ ] Model versioned and retrievable from `model_versions` table
- [ ] Background re-scoring runs without memory leak over 30-minute run
- [ ] `pytest tests/ml/ -v` passes with feature extraction and prediction unit tests

### Milestone Demo Script (Week 9)
```bash
# Run a fresh agent execution that is scripted to fail (tool_timeout scenario)
make run-scenario SCENARIO=tool_timeout
# Wait 60 seconds for telemetry to accumulate
# Fetch prediction — should show high probability before execution completes
curl -X POST localhost:8000/predictions/infer \
  -d '{"execution_id": "THAT_EXECUTION_ID"}' | python -m json.tool
# Narrative: "The system predicted failure 45 seconds before the execution crashed.
#  SHAP says retry_count was the top signal."
```

---

## Phase 3 — RCA + Recovery (Weeks 10–14)

### Goal
Complete the core loop: failure detection triggers Root Cause Analysis, RCA output drives recovery strategy selection, recovery is executed via LangGraph, outcome is verified, and human approval gates high-risk actions. By the end of Week 14, the system can detect, diagnose, recover, and verify — autonomously for low-risk failures, with human-in-the-loop for high-risk ones.

### Scope

**Root Cause Analysis Engine**

*Rule-based layer (fast, deterministic):*
- Decision tree of failure type signatures → root cause hypotheses
- Rules encoded as YAML (not hardcoded Python) for maintainability
- Input: `telemetry_events` + feature vector. Output: `{failure_type, hypothesis, confidence, evidence}`
- Covers: `tool_timeout`, `rate_limit`, `invalid_args`, `context_overflow`, `excessive_retries` with high confidence

*LLM layer (Ollama — slow, flexible):*
- Triggered when rule-based confidence < 0.65 or failure type is `unknown`
- Prompt template: structured context injection (last N telemetry events, feature vector, rule-layer output) **compressed to fit within 1200 tokens** (leaving headroom in 2048-token context window)
- Grounding constraint: LLM response must cite specific telemetry event IDs — hallucinations rejected if no citation found
- **Model: `qwen2.5:1.5b-instruct-q4_K_M` (default, ~900 MB VRAM on GTX 1650), optional `qwen2.5:3b-instruct-q4_K_M` if VRAM budget confirmed**
- Context window: **2048 tokens (hard cap set via `OLLAMA_CONTEXT_LENGTH=2048`)**
- Concurrency: **1 request at a time (`OLLAMA_NUM_PARALLEL=1`)**; additional requests queued in-process
- Output parsing: structured JSON response (`format: "json"`) with `failure_type`, `root_cause`, `evidence_refs`, `confidence`, `recommended_strategy`
- Fallback: if LLM response fails JSON parsing 2× → use rule-layer output even if low confidence
- CPU fallback: if Ollama GPU offloading fails, inference runs on CPU (~8-15 tok/s); documented in startup health check

**Recovery Orchestration (LangGraph)**

LangGraph state machine with the following nodes:
1. `assess_risk` — classify recovery as LOW/MEDIUM/HIGH risk based on strategy type and agent history
2. `request_approval` — if HIGH risk: write to `recovery_actions` with `status=PENDING_APPROVAL`, emit notification
3. `wait_for_approval` — poll for approval (timeout: 5 minutes → escalate to `auto_reject`)
4. `select_strategy` — map `(failure_type, risk_level)` → recovery strategy
5. `execute_recovery` — invoke strategy implementation
6. `verify_outcome` — confirm recovery succeeded (re-run health check on affected component)
7. `update_state` — write final outcome to `recovery_actions` table

**9 Recovery Strategies (fully implemented):**

| # | Strategy | Trigger Condition | Safety Level |
|---|----------|-------------------|--------------|
| 1 | `retry_with_backoff` | Transient tool failure | LOW — idempotent |
| 2 | `tool_substitution` | Tool unavailable, alternative exists | LOW |
| 3 | `context_pruning` | Context overflow (token limit exceeded) | MEDIUM |
| 4 | `task_decomposition` | Task too complex for single execution | MEDIUM |
| 5 | `rate_limit_pause` | API rate limit hit | LOW — just wait |
| 6 | `checkpoint_restart` | Execution corrupted, checkpoint exists | MEDIUM |
| 7 | `human_escalation` | No automated strategy available | LOW (escalates) |
| 8 | `agent_restart` | Agent process unresponsive | HIGH |
| 9 | `graceful_degradation` | Critical failure, partial result acceptable | MEDIUM |

**Recovery Verification**
- Each strategy has a `verify()` method: runs post-recovery health check
- Verification checks: execution resumed and produced output, tool call succeeded, error rate dropped below threshold
- Verification timeout: 2 minutes; if unverified → mark `outcome=UNVERIFIED`, do not claim success
- False recovery prevention: `outcome=SUCCESS` only if `verify()` returns `True`

**Human Approval Workflow**
- `GET /recovery/pending` — list actions awaiting approval
- `POST /recovery/{action_id}/approve` — approve with optional comment
- `POST /recovery/{action_id}/reject` — reject + reason (required)
- Timeout handling: 5-minute window → auto-reject (agent stalls only until timeout, never indefinitely)
- Audit trail: every approval/rejection logged to `audit_log`

**Circuit Breakers**
- Per-agent circuit breaker: if >3 recovery attempts in 10 minutes → open circuit, halt further attempts, alert human
- Per-strategy circuit breaker: if strategy fails >50% over last 20 uses → disable strategy, re-enable after 1 hour
- Global recovery budget: max 10 recovery actions/minute system-wide (token bucket algorithm)

### Task Breakdown

| Task | Owner Component | Est. Days | Dependencies | Risk |
|------|----------------|-----------|--------------|------|
| Rule-based RCA engine (YAML rules) | RCA | 2.5 | Phase 2 | Medium |
| RCA rule coverage: 5 failure types | RCA | 1.5 | Rule engine | Low |
| Ollama integration + prompt template | RCA | 2 | Rule engine | High — LLM quality uncertain |
| LLM grounding constraint + JSON parser | RCA | 1.5 | Ollama | High |
| LLM fallback logic | RCA | 0.5 | Ollama | Low |
| RCA API endpoints + DB persistence | RCA / API | 1 | RCA engine | Low |
| LangGraph state machine scaffold | Recovery Orch | 2 | RCA | High — LangGraph learning curve |
| `assess_risk` + `select_strategy` nodes | Recovery Orch | 1.5 | LangGraph | Medium |
| `execute_recovery` node + dispatch table | Recovery Orch | 1 | Strategy impls | Medium |
| Recovery strategies 1–4 (low risk) | Recovery Orch | 2 | Dispatch table | Low |
| Recovery strategies 5–9 (med/high risk) | Recovery Orch | 2 | Dispatch table | Medium |
| Recovery `verify()` methods per strategy | Recovery Orch | 2 | Strategies | High — correctness matters |
| Human approval API + timeout handling | API Gateway | 1.5 | Recovery API | Medium |
| Circuit breakers (per-agent, per-strategy, global) | Recovery Orch | 1.5 | Recovery | Medium |
| `audit_log` writes for all actions | DB Layer | 0.5 | All above | Low |
| Phase 3 integration test (full loop) | Tests | 2 | All above | Medium |

**Total estimated: ~27 days → fits 5-week sprint with buffer**

### Deliverable
Run the `tool_timeout` injection scenario and observe:
1. Telemetry shows tool latency spike → prediction probability crosses 0.80 threshold
2. RCA engine outputs: `{failure_type: "tool_timeout", root_cause: "HTTP client exceeded 30s timeout calling search API", confidence: 0.91}`
3. Recovery orchestrator selects `retry_with_backoff` (LOW risk → no approval needed)
4. Recovery executes; verification confirms execution resumed
5. `GET /recovery/{action_id}` shows `status=COMPLETED, outcome=SUCCESS, verified=true`

### Definition of Done
- [ ] Rule-based RCA correctly classifies ≥5 failure types with >85% accuracy on labeled test set
- [ ] LLM RCA citations reference actual telemetry event IDs (grounding check passes on 100% of responses)
- [ ] All 9 recovery strategies have implementations and `verify()` methods
- [ ] LangGraph state machine transitions are logged; dead-letter queue for stuck states
- [ ] `retry_with_backoff` strategy succeeds on `tool_timeout` scenario ≥90% of test runs
- [ ] Human approval timeout (5 min) auto-rejects without leaving agent stalled
- [ ] Circuit breaker opens after 3 failed recovery attempts; re-closes after cooldown
- [ ] `GET /recovery/pending` returns correct pending actions
- [ ] Full loop (detect → diagnose → recover → verify) completes in <3 minutes for LOW-risk strategies
- [ ] `pytest tests/rca/ tests/recovery/ -v` passes

### Milestone Demo Script (Week 14)
```bash
# Inject a rate_limit failure
make run-scenario SCENARIO=rate_limit
# Watch logs: prediction fires → RCA runs → recovery executes
docker compose logs -f api | grep -E "(PREDICTION|RCA|RECOVERY)"
# After ~90 seconds, check the full report
curl localhost:8000/executions/{id}/report | python -m json.tool
# Narrative: "System caught the rate limit, diagnosed it, applied pause+retry,
#  verified the execution resumed. No human intervention needed."
```

---

## Phase 4 — Dashboard + Hardening (Weeks 15–18)

### Goal
Wrap the platform in a professional, demo-worthy React dashboard. Harden the system with CI/CD, test coverage, and security controls. Prepare the portfolio story.

### Scope

**React Dashboard**
- Vite + React 18 + TypeScript + Tailwind CSS + Recharts
- Pages:
  1. **Overview** — system health, active executions, failure rate trend (line chart), last 5 recoveries
  2. **Agent Health** — per-agent execution history, health score timeline, heatmap of failure types
  3. **Live Executions** — real-time WebSocket feed of active executions with status badges
  4. **Failure Predictions** — table of recent predictions with probability gauge, SHAP explanation panel
  5. **Recovery History** — full recovery action log with expandable RCA + strategy detail
  6. **ML Performance** — model F1 / AUC trend over time, feature importance bar chart, confusion matrix
  7. **Pending Approvals** — human approval queue with approve/reject buttons

**WebSocket Real-Time Streaming**
- FastAPI WebSocket endpoint: `ws://localhost:8000/ws/executions`
- Server pushes: `execution_started`, `prediction_updated`, `recovery_triggered`, `recovery_completed`
- Client-side event handler updates React state without page refresh
- Reconnect logic: exponential backoff on disconnect

**GitHub Actions CI/CD**
- `ci.yml`: on PR — `pytest`, `mypy`, `ruff`, `eslint`, build Docker image
- `cd.yml`: on merge to `main` — rebuild containers, run smoke test, tag release
- Code coverage badge in README (target: ≥80% backend, ≥70% frontend)
- Secrets managed via GitHub Actions secrets (never in repo)

**Security Hardening**
- API authentication: API key header (`X-API-Key`) for all non-health endpoints
- Rate limiting: `slowapi` decorator, 100 req/min per key
- Input validation: Pydantic strict mode on all request bodies
- SQL injection prevention: SQLAlchemy ORM only (no raw SQL except migrations)
- Secrets: `python-dotenv` + `.env.example` (no defaults for production values)
- Docker: non-root user in all containers, read-only filesystem where possible
- Dependency audit: `pip audit` + `npm audit` in CI

**Test Coverage Hardening**
- Unit: ≥80% coverage on all backend modules
- Integration: full scenario tests for all 10 failure types
- ML: model evaluation regression test (fail CI if F1 drops below 0.68)
- Frontend: Vitest unit tests for all custom hooks and utility functions
- Load test: `locust` script — 50 concurrent fake executions, measure API p99 < 500ms

### Task Breakdown

| Task | Owner Component | Est. Days | Dependencies | Risk |
|------|----------------|-----------|--------------|------|
| Vite + React scaffold + routing | Frontend | 1 | Phase 3 | Low |
| Overview dashboard page | Frontend | 1.5 | API | Low |
| Agent Health page | Frontend | 1.5 | API | Low |
| Live Executions + WebSocket client | Frontend | 2 | WebSocket API | Medium |
| Failure Predictions page + SHAP panel | Frontend | 2 | Prediction API | Low |
| Recovery History page | Frontend | 1.5 | Recovery API | Low |
| ML Performance page (charts) | Frontend | 1.5 | Model metrics API | Low |
| Pending Approvals page | Frontend | 1 | Approval API | Low |
| WebSocket server endpoint | API Gateway | 1 | Phase 3 | Medium |
| WebSocket reconnect + broadcast logic | API Gateway | 1 | WS endpoint | Medium |
| GitHub Actions CI pipeline | Infra | 1 | All | Low |
| GitHub Actions CD pipeline | Infra | 0.5 | CI | Low |
| API key auth + rate limiting | API Gateway | 0.5 | FastAPI | Low |
| Security hardening (Dockerfile, etc.) | Infra | 1 | All | Low |
| Backend test coverage to ≥80% | Tests | 2 | All | Medium |
| Integration tests: 10 failure scenarios | Tests | 2 | All | Medium |
| ML regression test in CI | Tests / ML | 0.5 | CI | Low |
| Locust load test + baseline | Tests | 1 | Phase 4 | Low |
| README + portfolio writeup | Docs | 1.5 | All | Low |

**Total estimated: ~24 days → fits 4-week sprint with buffer**

### Deliverable
A fully running platform with:
- Professional dashboard accessible at `http://localhost:3000`
- Real-time failure predictions visible as they happen
- Recovery history with full audit trail
- CI/CD passing on GitHub

### Definition of Done
- [ ] All 7 dashboard pages render without console errors
- [ ] WebSocket stream delivers updates within 2 seconds of server event
- [ ] GitHub Actions CI passes on a clean branch (`pytest`, `mypy`, `ruff`, `eslint`)
- [ ] Backend test coverage ≥80% reported in CI
- [ ] All 10 failure scenario integration tests pass
- [ ] ML regression test in CI: F1 ≥0.68 or build fails
- [ ] API key authentication blocks unauthenticated requests (401 on missing key)
- [ ] `pip audit` reports no high-severity vulnerabilities
- [ ] `docker compose up` spins up everything (including React frontend via nginx) cleanly
- [ ] `locust` load test: p99 API response < 500ms at 50 concurrent users

### Milestone Demo Script (Week 18)
```bash
docker compose up -d
# Open browser to http://localhost:3000
# Navigate to Live Executions — show real-time updates
# Inject tool_timeout scenario — watch prediction gauge move to HIGH
# Watch recovery auto-trigger, see recovery history entry appear
# Navigate to ML Performance — show F1 trend, feature importance
# Narrative: "This is a production-grade ML reliability platform.
#  Here's the ML, here's the system, here's the evidence it works."
```

---

## Milestone Checkpoints Summary

| Milestone | Week | Demo Focus | Key Metric |
|-----------|------|------------|------------|
| M1 — Infrastructure Live | 4 | Docker Compose up, seed data queryable, health API | 500 executions seeded |
| M2 — Prediction Working | 9 | Live failure probability prediction with SHAP | F1 ≥ 0.70 |
| M3 — Full Recovery Loop | 14 | End-to-end: detect → diagnose → recover → verify | Recovery rate ≥ 60% |
| M4 — Production-Ready | 18 | Full dashboard, CI/CD, security, load tested | p99 API < 500ms |

---

## Testing Strategy

### Unit Test Checkpoints
- **Week 2:** CRUD operations, Pydantic model validation, seed script
- **Week 4:** AgentSimulator archetype outputs, TelemetryEmitter event schema
- **Week 6:** Feature extraction worker: 22 features computed correctly from raw events
- **Week 8:** XGBoost: prediction output schema, SHAP explanation format
- **Week 11:** RCA rule engine: correct classification on 5 failure types
- **Week 13:** LangGraph state transitions, circuit breaker logic
- **Week 16:** React hooks, utility functions (Vitest)

### Integration Test Checkpoints
- **Week 4 (M1):** Full seed → store → query pipeline
- **Week 9 (M2):** Simulation → telemetry → feature extraction → prediction
- **Week 14 (M3):** 10 failure scenario injection → detect → RCA → recovery → verify
- **Week 18 (M4):** Full system under load (Locust), CI/CD pipeline

### ML Evaluation Checkpoints
- **Week 7:** Isolation Forest contamination tuning on held-out anomaly set
- **Week 8:** XGBoost: F1, ROC-AUC, PR-AUC on time-ordered test split; confusion matrix
- **Week 9:** SHAP feature importance alignment with domain knowledge (sanity check)
- **Week 11:** RCA classification accuracy vs ground-truth labeled test scenarios
- **Week 18:** ML regression test locked in CI (F1 ≥ 0.68 gate)

---

## Research Extension Tasks

These are explicitly **post-MVP** and should not be started until all Phase 3 definitions of done are met. They are designed in from the architecture to be additive (not requiring refactoring).

### Online Learning
- **Goal:** Model adapts to new agent behavior without full retraining
- **Approach:** `river` library for incremental XGBoost updates; model receives new labeled examples from verified recovery outcomes
- **Design hook:** `Model Management Service` already stores versioned artifacts; add `update_model()` endpoint that accepts new training rows
- **Challenge:** Concept drift detection (use Page-Hinkley test); avoid catastrophic forgetting
- **Estimated effort:** 5–8 days

### Multi-Agent Coordination Monitoring
- **Goal:** Detect failures that emerge from agent-to-agent interaction (not single-agent failures)
- **Approach:** Extend telemetry schema with `parent_execution_id` and `agent_to_agent_call` event type; build graph-based failure propagation detector
- **Design hook:** `telemetry_events.payload` JSONB already supports arbitrary extension
- **Estimated effort:** 7–10 days

### Cost Optimization
- **Goal:** Predict which executions are likely to exceed token budget; truncate or decompose proactively
- **Approach:** Add `context_token_count` trajectory modeling; alert when token burn rate × remaining steps exceeds budget
- **Design hook:** Already a feature in the 22-feature vector (`context_token_count`)
- **Estimated effort:** 3–5 days

### Federated Learning / Privacy-Preserving Training
- **Goal:** Train on telemetry from multiple organizations without sharing raw data
- **Approach:** Federated averaging (Flower framework); each deployment trains locally, shares model gradients only
- **Estimated effort:** 15–20 days (significant research component)

---

*Last updated: Phase planning complete. See EVALUATION_PLAN.md for metric targets and experimental design. See RISKS_AND_CHALLENGES.md for risk register.*
