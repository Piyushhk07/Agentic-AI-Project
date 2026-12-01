# Shadow-Mode In-Flight Failure Prediction (`Task 1.4.4.3`)

> **Status:** `SHADOW MODE — READ ONLY`  
> **Safety Invariant:** Shadow predictions never interrupt, pause, retry, cancel, modify, or trigger autonomous recovery for any agent execution.

---

## 1. Architecture & Prediction Lifecycle

1. **Startup Model Loading:** During FastAPI `lifespan` startup (`backend/app/main.py`), `ShadowPredictionService.load_model()` loads the exported bundle once from `ml/artifacts/shadow_checkpoint_v1/`:
   - `xgboost_variant_b.joblib` (23 features, excluding `recent_failure_rate_1h`)
   - `platt_calibrator.joblib` (validation-fitted `LogisticRegression`)
   - `shadow_model_manifest.json` (SHA-256 verification, `model_version="checkpoint-xgb-b-v1.0.0"`, `feature_schema_version="1.0.0"`, `threshold=0.58`)
   - If artifacts are missing or fail SHA-256 checks, the service degrades gracefully (`model_available=False`) without blocking API startup or agent execution.
2. **Non-Blocking Trigger:** After `AgentService.save_simulated_execution()` commits, `enqueue_shadow_checkpoints_safe()` publishes lightweight `(execution_id, checkpoint_policy)` triggers to the dedicated Redis Stream `telemetry:shadow_checkpoints` with a 1-second timeout. Any Redis error is caught and logged so execution is unaffected.
3. **Isolated Async Worker:** `ShadowStreamWorker` consumes from `telemetry:shadow_checkpoints` using consumer group `shadow_prediction_group` (never reading `telemetry:events`), recovers pending messages (`0` → `>`) on restart, bounds concurrency via `asyncio.Semaphore(settings.shadow_worker_concurrency)`, and acknowledges (`XACK`) only after idempotent DB persistence.
4. **Point-in-Time Feature Extraction & Inference:** `extract_live_checkpoint_features()` extracts features at `checkpoint_time = T` for `early_step_2` and `mid_50pct` using `created_at <= T`, `step_end <= T`, `tc_available_at <= T`, and pre-start history `< started_at`. CPU XGBoost + Platt calibration runs in `asyncio.to_thread()` with `shadow_inference_timeout_seconds=2.0`.
5. **Idempotent Persistence:** `shadow_predictions` enforces `UNIQUE (execution_id, checkpoint_policy)` via `ON CONFLICT DO NOTHING`.

---

## 2. Known Limitations

- **Ingestion-Time Limitation:** PostgreSQL `telemetry_events` lacks an `ingested_at` column; live/historical extraction filters by `created_at <= T`.
- **Non-Tool Failures:** As documented in Task 1.4.4.2.1, `agent_reasoning_loop`, `partial_failure`, and `invalid_tool_response` had low/zero recall in offline evaluation.
- **No Frontend Directory:** No `frontend/` application exists in this repository yet; shadow metrics are exposed via `/api/v1/predictions/shadow/*` and `/api/v1/observability/overview`.

---

## 3. API Endpoints (Read-Only)

- `GET /api/v1/predictions/shadow/overview` — Total predictions, counts by policy, alert count, error count, duplicate count, avg/p50/p95 inference latency, queue depth, pending events.
- `GET /api/v1/predictions/shadow/health` — Model availability, version, feature schema version, load time, worker status.
- `GET /api/v1/predictions/shadow` — Paginated list with filters (`execution_id`, `agent_id`, `checkpoint_policy`, `alert_decision`, `model_version`, `start_time`, `end_time`).
- `GET /api/v1/predictions/shadow/executions/{execution_id}` — All shadow predictions for an execution.
- `GET /api/v1/predictions/shadow/{prediction_id}` — Single shadow prediction by UUID.

---

## 4. Enabling / Disabling Safely

Set `SHADOW_PREDICTION_ENABLED=false` in `.env` (or environment variables) and restart the API server to disable both checkpoint enqueuing and the shadow stream worker without affecting execution or telemetry pipelines.

