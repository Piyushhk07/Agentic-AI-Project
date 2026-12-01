# RCA Operations Guide (`Task 1.5.1`)

## 1. Queue Isolation & Worker Reliability
- **Stream:** `telemetry:rca_requests` (isolated from `telemetry:events` and `telemetry:shadow_checkpoints`).
- **Consumer Group:** `rca_consumer_group` with deterministic `consumer_id="rca-worker-primary"`.
- **Recovery:** On restart, `RcaStreamWorker` reads pending PEL messages (`"0"`) before new messages (`">"`) and issues `XACK` only after idempotent DB persistence (`ON CONFLICT (execution_id, analysis_type) DO NOTHING`).

## 2. API Endpoints
- `POST /api/v1/rca/executions/{execution_id}` — Trigger/retrieve confirmed RCA (`202 Accepted`).
- `POST /api/v1/rca/predictions/{prediction_id}` — Trigger/retrieve provisional predictive RCA (`202 Accepted`).
- `GET /api/v1/rca` — Paginated RCA list (`execution_id`, `analysis_type`, `rca_status`, `failure_type` filters).
- `GET /api/v1/rca/{rca_id}` — Detailed RCA report.
- `GET /api/v1/rca/executions/{execution_id}` — All RCA reports for an execution.
- `GET /api/v1/rca/health` — RCA worker, Ollama LLM, and pgvector availability.
- `GET /api/v1/observability/overview` — Includes `rca` summary metrics.

## 3. Security & Prompt-Injection Protections
- Secrets (`Bearer ...`, `sk-...`, `api_key=...`) are redacted via `sanitize_text()`.
- Untrusted log/tool summaries are isolated inside `<untrusted_evidence>` tags and system instructions forbid following commands embedded in telemetry.
## 4. Ollama Circuit Breaker & Validation Commands
- **Circuit Breaker:** `OLLAMA_CONNECT_TIMEOUT_SECONDS=0.5`, `OLLAMA_HEALTH_CACHE_TTL_SECONDS=15.0`, `OLLAMA_CIRCUIT_FAILURE_THRESHOLD=2`, `OLLAMA_CIRCUIT_COOLDOWN_SECONDS=30.0`. After 2 consecutive failures, Ollama calls short-circuit in `<1 ms` to deterministic RCA for 30s, then automatically probe half-open on the next request.
- **Focused RCA Tests (Windows `.venv`):**
  `.\.venv\Scripts\python.exe -m pytest backend/tests/unit/test_rca_pipeline.py backend/tests/integration/test_rca_pipeline_api.py -v --tb=short`
- **Live Ollama Validation (requires `ollama serve` + `ollama pull qwen2.5:1.5b-instruct-q4_K_M`):**
  `.\.venv\Scripts\python.exe scripts/validate_ollama_rca.py`

