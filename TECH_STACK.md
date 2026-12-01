# Technology Stack — Agentic AI Failure Prediction & Self-Healing Platform

> **Status:** Approved for MVP development — Hardware-Aware Revision  
> **Last Updated:** 2026-11-19 (Revised for GTX 1650 / 8 GB RAM constraints)  
> **Author:** Senior Staff Engineering

> [!IMPORTANT]
> This document was revised to reflect the actual development hardware: **NVIDIA GeForce GTX 1650 (4 GB VRAM), 8 GB RAM, Intel Core i5, Windows OS**. All LLM model choices, Docker resource budgets, and GPU assumptions have been updated accordingly. Do not revert to the previous llama3:8b recommendation without validating VRAM headroom.

---

## 1. Stack Overview Table

Every dependency in this project must appear in this table. If you add a new dependency, add a row here first and justify it. See [AGENTS.md](./AGENTS.md) Rule #10.

| Technology | Version | Category | Justification | Alternatives Considered | Why Alternative Rejected |
|---|---|---|---|---|---|
| **Python** | 3.11 | Primary Language | Mature async support via `asyncio`; best-in-class ML/AI ecosystem; `3.11` specifically for ~25% perf gains over 3.10 and stable `tomllib`/`exception notes`. | Python 3.12, Go, Rust | 3.12 too new for some ML libs at project start; Go/Rust lack ML ecosystem depth required for XGBoost, PyTorch, LangGraph |
| **FastAPI** | 0.111+ | Web Framework | Native `async def` support, automatic OpenAPI/JSON Schema generation from Pydantic models, high throughput, production-proven. | Flask, Django REST, aiohttp | Flask/Django are sync-first (Flask async is bolted on); aiohttp lacks automatic schema generation and has smaller ecosystem |
| **Pydantic** | v2.7+ | Data Validation | 5–50× faster than v1 via Rust core; v2 `model_config = ConfigDict(...)` API enforced project-wide; used by FastAPI natively. | v1, attrs, marshmallow | v1 is deprecated; attrs lacks JSON schema generation; marshmallow requires separate schema + model definitions |
| **LangGraph** | 0.2+ | Agent Orchestration | Stateful, cyclic graph-based agent workflows; first-class support for conditional edges, human-in-the-loop, and streaming; native LangChain integrations. | AutoGen, CrewAI, raw LangChain | AutoGen uses an actor model that is hard to introspect and test deterministically; CrewAI hides too much state and is opinionated about personas; raw LangChain chains are acyclic and can't model retry loops or conditional recovery paths |
| **scikit-learn** | 1.5+ | ML — Baseline Models | Standard ML algorithms (IsolationForest, LogisticRegression, RandomForest) for baseline anomaly detection and feature engineering pipelines. | Statsmodels, MLlib | Statsmodels is stats-focused not ML; MLlib requires a Spark cluster — overkill for single-node MVP |
| **Pandas** | 2.2+ | Data Engineering / ML Datasets | Tabular dataset construction, point-in-time feature aggregation, temporal splitting, quality validation, and CSV export on CPU. | Polars, raw csv/dicts | Polars adds Arrow/Rust ecosystem divergence from scikit-learn/XGBoost; raw dicts lack vectorized NaN/type/duplicate checks |
| **XGBoost** | 2.0+ | ML — Primary Classifier | Best-in-class tabular classifier; **CPU-first for MVP** (`tree_method='hist'`, no GPU required); faster training than LightGBM on small synthetic datasets; excellent feature importance for SHAP. GPU (`device='cuda'`) is an optional future flag, not required. | LightGBM, CatBoost | LightGBM is marginally faster on very large datasets but XGBoost has better SHAP integration; CatBoost excels at categorical features but our telemetry data is predominantly numeric |
| **SHAP** | 0.45+ | Model Explainability | Model-agnostic, theoretically grounded (Shapley values); TreeExplainer for XGBoost is O(TLD) exact; produces both local and global explanations essential for RCA. | LIME | LIME is locally-faithful but not globally consistent; SHAP values are additive and sum to the prediction — mandatory for auditable failure explanations in this platform |
| **PyTorch** | 2.3+ | Deep Learning / Embeddings | Used for sequential anomaly detection (LSTM on execution traces) and generating execution embeddings. **CPU-only for MVP.** GTX 1650 (4 GB VRAM) can run small training jobs as an optional research extension, but MVP training (synthetic dataset ~5000 rows) is fast enough on CPU. | TensorFlow, JAX | TensorFlow has declining ecosystem share; JAX is research-first; PyTorch is the standard for production DL inference |
| **Ollama** | 0.3+ | Local LLM Inference | Single binary; automatic GPU detection (GTX 1650 supported via CUDA 12 on Windows); OpenAI-compatible `/api/chat` REST endpoint; model pull via CLI; zero cloud dependency in full-local mode. **Primary model: `qwen2.5:1.5b-instruct-q4_K_M` (~1.0 GB VRAM). Optional: `qwen2.5:3b-instruct-q4_K_M` (~2.0 GB VRAM).** Context window capped at 2048 tokens. One model loaded at a time. | llama.cpp directly, LM Studio | llama.cpp requires manual compilation and has no built-in REST server; LM Studio has a GUI but no programmatic API and is not headless/server-deployable |
| **OpenTelemetry Python SDK** | 1.25+ | Observability — Tracing | Vendor-neutral standard; auto-instrumentation for FastAPI, SQLAlchemy, Redis, httpx; exports to Jaeger/OTLP; future-proof migration path to any backend. | Custom logging, Datadog agent | Custom logging is not standardized — no trace correlation; Datadog agent is paid and cloud-dependent, contradicting zero-cost local mode |
| **Prometheus** | 2.52+ | Observability — Metrics | Pull-based metrics scraping; native Docker Compose integration; pairs with Grafana for dashboards. | InfluxDB, StatsD | InfluxDB is push-based and requires separate time series DB; StatsD lacks rich query language |
| **prometheus-fastapi-instrumentator** | 7.0+ | Metrics — FastAPI Integration | Zero-boilerplate Prometheus metrics for FastAPI: request count, latency histograms, in-flight requests per endpoint. | Manual instrumentation | Manual instrumentation is error-prone and verbose; this lib covers 95% of needed HTTP metrics automatically |
| **PostgreSQL** | 16 | Primary Database | ACID, JSONB for payload storage, `pgvector` extension for vector similarity, row-level security, mature ecosystem. | MySQL, SQLite, MongoDB | MySQL lacks native vector search; SQLite not suitable for concurrent writes in multi-service setup; MongoDB is schemaless which conflicts with our strict telemetry schema policy |
| **pgvector** | 0.7+ | Vector Search | Native PostgreSQL extension — no extra infrastructure; stores RCA semantic embeddings alongside relational data; HNSW index for sub-millisecond similarity search at MVP scale. | Pinecone, Weaviate, Qdrant, Chroma | Pinecone/Weaviate require external services (cost + network hop); Qdrant/Chroma require a separate process to manage; pgvector reuses existing PG connection pool — zero added infra for MVP |
| **Redis** | 7.2+ | Caching / Pub-Sub / Task Queue | Sub-millisecond cache; Pub/Sub for telemetry event fanout; Redis Streams for lightweight task queuing without a full broker. | Kafka, RabbitMQ, Celery+broker | Kafka is operationally heavy (ZooKeeper/KRaft, topic replication) — unjustified for MVP throughput; RabbitMQ adds AMQP complexity; Celery requires a separate broker anyway — asyncio + Redis Streams achieves the same at lower overhead |
| **SQLAlchemy** | 2.0+ | ORM | Async-native in 2.0 (`AsyncSession`); supports Core + ORM patterns; excellent Alembic migration support; well-typed with mypy plugin. | Tortoise ORM, databases, raw psycopg3 | Tortoise is async-only (harder migration story); raw psycopg3 requires manual query building; SQLAlchemy 2.0 async is production-proven with FastAPI |
| **Alembic** | 1.13+ | Database Migrations | The standard migration tool for SQLAlchemy; autogenerate from model diffs; revision history. | Flyway, Liquibase | Flyway/Liquibase are Java-centric; Alembic integrates natively with SQLAlchemy models |
| **React** | 18.3+ | Frontend Framework | Concurrent rendering for real-time telemetry streams; large ecosystem; team familiarity. | Vue 3, Svelte, Angular | Vue/Svelte are strong but have smaller ecosystems for the specific chart/table libs needed; Angular is too heavy for a focused dashboard |
| **TypeScript** | 5.4+ | Frontend Language | Strict typing prevents runtime errors in complex telemetry data structures; pairs with Pydantic schema generation for end-to-end type safety. | JavaScript | No justification to use plain JS when the backend uses strict Pydantic types — type drift between frontend and backend is a primary bug source |
| **Vite** | 5.3+ | Frontend Build Tool | Near-instant HMR; native ESM; significantly faster than Webpack; simple config. | CRA (Create React App), Next.js, Webpack | CRA is deprecated and slow; Next.js adds SSR/SSG complexity unnecessary for a data dashboard SPA; Webpack config overhead is not justified |
| **Tailwind CSS** | 3.4+ | Frontend Styling | Utility-first; no CSS bundle bloat (purged at build); consistent design tokens; pairs well with component libraries. | MUI (Material UI), Chakra UI, styled-components | MUI imposes Google Material Design constraints and large bundle; Chakra requires wrapping every element in its primitives; styled-components adds runtime CSS generation overhead |
| **Recharts** | 2.12+ | Frontend Charting | React-native (uses SVG + React components); composable; easy real-time updates via state; good TypeScript types. | D3.js, Chart.js, Victory | D3 requires imperative DOM manipulation — fights React's declarative model; Chart.js is Canvas-based, harder to style with Tailwind; Victory has excellent API but slower render performance for high-frequency telemetry streams |
| **Docker** | 26+ | Containerization | Reproducible builds; isolation; prerequisite for Docker Compose orchestration. | Podman | Podman is rootless by default (good) but Docker Desktop is the standard on macOS/Windows dev environments and has better Compose tooling |
| **Docker Compose** | 2.27+ | Local Orchestration | Single `docker-compose.yml` to run PostgreSQL, Redis, Prometheus, Ollama, backend, frontend in one command. | Kubernetes (local: minikube/kind), Skaffold | Kubernetes is production infra, not local dev tooling; overkill for single-developer MVP; migration path documented in ARCHITECTURE.md |
| **GitHub Actions** | — | CI/CD | Zero infrastructure cost for public/private repos; matrix builds; native Docker layer caching; Marketplace actions for coverage reports. | Jenkins, GitLab CI, CircleCI | Jenkins requires self-hosted infrastructure; GitLab CI requires GitLab; CircleCI has limited free tier |
| **Pytest** | 8.2+ | Testing Framework | De-facto Python standard; plugin ecosystem (asyncio, httpx, cov, mock). | unittest, nose2 | unittest is verbose and class-based; nose2 is effectively unmaintained |
| **pytest-asyncio** | 0.23+ | Async Testing | Enables `async def` test functions and fixtures; required for FastAPI + SQLAlchemy async test coverage. | anyio | anyio is excellent but pytest-asyncio is the standard FastAPI community choice |
| **httpx** | 0.27+ | Async HTTP Client + Test Client | Used both as production async HTTP client (Ollama calls, webhook delivery) and as `AsyncClient` in integration tests. | requests, aiohttp | `requests` is sync-only; `aiohttp` lacks the unified sync/async + test client pattern that `httpx` provides |
| **python-jose** | 3.3+ | JWT Encoding/Decoding | RS256/HS256 JWT creation and verification for API authentication tokens. | PyJWT | PyJWT is equally valid; python-jose was chosen for its broader algorithm support and JWKS integration |
| **passlib** | 1.7+ | Password Hashing | bcrypt/argon2 wrappers with timing-safe comparison; well-audited. | hashlib directly | hashlib provides raw primitives — using it directly for passwords is a common security mistake |
| **pydantic-settings** | 2.3+ | Configuration Management | Loads settings from `.env` files and environment variables into typed Pydantic models; first-class FastAPI integration. | python-dotenv, dynaconf | python-dotenv loads strings only — no type coercion; dynaconf has more features than needed |
| **ruff** | 0.4+ | Linting + Formatting | Replaces flake8 + isort + black in one Rust-based tool; 10–100× faster; enforces PEP 8, import order, and common bug patterns. | flake8 + black + isort | Three separate tools with complex interaction; ruff unifies them with one config |
| **Celery** | — | Background Tasks | **NOT USED in MVP.** asyncio + Redis Streams chosen instead. | *(see note below)* | Celery requires a broker (Redis or RabbitMQ) plus a Celery worker process plus result backend — three moving parts. For MVP async workloads (telemetry ingestion, model inference scheduling), `asyncio` background tasks dispatched via `BackgroundTasks` (FastAPI) and Redis Streams are sufficient. Celery to be reconsidered post-MVP if task volume exceeds single-worker capacity. |

---

## 2. Architecture Decision: Celery vs asyncio

> **Decision: asyncio + Redis Streams for MVP**

| Factor | Celery | asyncio + Redis Streams |
|---|---|---|
| Infrastructure | Broker + Worker + Backend | Redis (already used) |
| Operational complexity | High | Low |
| Throughput at MVP scale (<1K events/min) | Overkill | Sufficient |
| Debugging | Flower dashboard | Redis CLI + logs |
| Migration effort to Celery later | Moderate (wrap tasks) | Low |

**Verdict:** asyncio background tasks for fast operations (<100ms); Redis Streams for durable, fanout-capable telemetry processing. Revisit if sustained event rate exceeds 10K events/min.

---

## 3. Hardware Requirements

### 3.1 Actual Development Hardware (Fixed Constraints)

> [!IMPORTANT]
> The following are the **actual** development hardware specifications. All resource budgets, model choices, and Docker limits in this document are calibrated to fit within these constraints. Do not design for higher specs without explicit confirmation.

| Component | Specification |
|---|---|
| **GPU** | NVIDIA GeForce GTX 1650 |
| **VRAM** | 4 GB GDDR5 |
| **RAM** | 8 GB DDR4 |
| **CPU** | Intel Core i5 (4 cores / 8 threads) |
| **OS** | Windows 10/11 |
| **IDE** | Antigravity (Standalone Application) |

### 3.2 Why the GTX 1650 Requires Careful Configuration

The GTX 1650 is a **Turing-architecture GPU (TU117, SM 7.5)**. It supports CUDA 12 and runs Ollama GPU acceleration, but its 4 GB VRAM is a strict ceiling. Key constraints:

| Constraint | Impact | Mitigation |
|---|---|---|
| 4 GB VRAM total | Only small quantized models fit | Use `q4_K_M` quantization; keep models ≤ 2 GB VRAM |
| VRAM shared with Windows OS/Display | Effective usable VRAM ≈ 3.3–3.6 GB | Leave 400–700 MB headroom for display driver |
| Cannot run Ollama + PyTorch training simultaneously on GPU | GPU resource contention, OOM errors | Schedule ML training during Ollama-idle windows; use CPU for XGBoost always |
| No NVLink / multi-GPU | Cannot shard larger models | Strictly enforce 1.5B–3B model ceiling |

### 3.3 Ollama GPU Compatibility — GTX 1650

> [!WARNING]
> Do not assume GPU acceleration works without verification. Run the checks below before development begins.

**Driver and CUDA requirements for Ollama on Windows (GTX 1650):**

| Requirement | Minimum Version | Notes |
|---|---|---|
| NVIDIA Display Driver | 525.60+ | Required for CUDA 12 support |
| CUDA Runtime (via driver) | 12.0+ | Bundled with driver ≥ 525; no separate CUDA Toolkit needed for Ollama |
| Ollama | 0.3+ | Automatically detects CUDA on Windows via `nvml.dll` |
| Windows | 10 (build 1903+) or 11 | WSL2 not required; Ollama runs natively on Windows |

**Verification steps (run before first use):**

```bash
# 1. Confirm GPU is visible to CUDA
nvidia-smi

# 2. Start Ollama server
ollama serve

# 3. Pull the primary model
ollama pull qwen2.5:1.5b-instruct-q4_K_M

# 4. Run a test prompt and verify GPU layer loading
ollama run qwen2.5:1.5b-instruct-q4_K_M "hello"
# Check Ollama logs for: "offloaded N/N GPU layers"
# If you see "offloaded 0/N GPU layers" → running on CPU (still functional, slower)

# 5. Check VRAM usage during inference
nvidia-smi --query-gpu=memory.used,memory.free --format=csv
```

**CPU fallback behavior:** If Ollama cannot offload layers to the GPU (driver issue, VRAM exhausted), it automatically falls back to CPU inference. For `qwen2.5:1.5b`, CPU inference is approximately 8–15 tokens/second on a Core i5 — slow but fully functional for async RCA jobs. Document this in `llm_client.py` with a startup health check log.

### 3.4 Local LLM Configuration

| Parameter | Value | Rationale |
|---|---|---|
| **Primary model** | `qwen2.5:1.5b-instruct-q4_K_M` | ~900 MB VRAM (q4_K_M quant); fits comfortably in 4 GB; instruction-tuned |
| **Optional model** | `qwen2.5:3b-instruct-q4_K_M` | ~2.0 GB VRAM; better reasoning for complex failure chains; use only if VRAM budget confirmed |
| **Context window** | 2048 tokens | Hard cap; prevents VRAM overflow; sufficient for structured evidence bundles |
| **Concurrent requests** | 1 | Only one model request at a time; queue additional requests |
| **Models loaded simultaneously** | 1 | `OLLAMA_MAX_LOADED_MODELS=1` env var; unloads previous model on switch |
| **GPU layers** | Auto-detected | Let Ollama decide based on available VRAM; do not hardcode |
| **Temperature** | 0.1 | Near-deterministic output for structured JSON RCA responses |
| **Format** | JSON (enforced) | Ollama `format: "json"` parameter prevents unstructured prose |

**Environment variables for Ollama service:**

```bash
OLLAMA_BASE_URL=http://localhost:11434
OLLAMA_RCA_MODEL=qwen2.5:1.5b-instruct-q4_K_M
OLLAMA_RCA_MODEL_EXPERIMENTAL=qwen2.5:3b-instruct-q4_K_M
OLLAMA_CONTEXT_LENGTH=2048
OLLAMA_MAX_LOADED_MODELS=1
OLLAMA_NUM_PARALLEL=1
```

> [!NOTE]
> `nomic-embed-text` for pgvector embeddings (~0.3 GB VRAM) is **deferred from MVP** because it cannot be loaded simultaneously with the RCA model on 4 GB VRAM. For MVP, pgvector embeddings will use a CPU-based sentence-transformers alternative (`all-MiniLM-L6-v2`, runs entirely on CPU with ~90 MB RAM). The pgvector architecture is preserved and can adopt Ollama-based embeddings in Phase 4 if VRAM budget allows.

### 3.5 ML Pipeline — CPU-First Configuration

All core ML components run on **CPU** for the MVP. This is a deliberate constraint, not a limitation:

| Component | Compute | Justification |
|---|---|---|
| **XGBoost** (inference) | CPU | `tree_method='hist'`; inference latency < 2 ms on CPU; no GPU needed |
| **XGBoost** (training) | CPU | Synthetic dataset ~5,000 rows; CPU training completes in < 60 seconds |
| **Isolation Forest** | CPU | scikit-learn; always CPU; no GPU support needed |
| **SHAP** (TreeExplainer) | CPU | TreeSHAP is O(TLD) — fast on CPU regardless of tree count |
| **Feature engineering** | CPU | Pure Python/SQL; no tensor operations |
| **sentence-transformers** (embeddings) | CPU | `all-MiniLM-L6-v2`; ~90 MB RAM; ~200 ms per embedding batch |
| **PyTorch LSTM** (optional research) | GTX 1650 (optional) | Only for Phase 4 research; small model (1–2 layer LSTM, ~1 MB); can fit in remaining VRAM after Ollama unloads |

> [!CAUTION]
> Never run Ollama model inference and PyTorch GPU training simultaneously on the GTX 1650. The combined VRAM requirement will exceed 4 GB and trigger CUDA OOM errors. Gate ML training jobs behind a `is_ollama_model_loaded()` check.

### 3.6 Total Memory Budget (8 GB RAM)

The entire MVP must run comfortably in 8 GB RAM. The following budget is validated against each service's documented requirements:

| Service | RAM Budget | Notes |
|---|---|---|
| **Windows OS + background processes** | ~1.5–2.0 GB | Baseline Windows 10/11 overhead |
| **Docker Desktop (VM overhead)** | ~0.5–1.0 GB | WSL2 backend; `wslhost.exe` + VM kernel |
| **PostgreSQL container** | 384 MB max | `shared_buffers=128MB`, `work_mem=4MB`, `max_connections=20` |
| **Redis container** | 128 MB max | `--maxmemory 128mb --maxmemory-policy allkeys-lru` |
| **Backend (FastAPI + ML models)** | 512 MB max | XGBoost model: ~20 MB; Isolation Forest: ~5 MB; feature pipeline: ~50 MB |
| **Frontend dev server (Vite)** | 256 MB max | Node.js dev server |
| **Ollama** (host process, model loaded) | ~1.2 GB RAM + VRAM | `qwen2.5:1.5b-q4_K_M`: ~900 MB VRAM + ~300 MB RAM |
| **Antigravity IDE** | ~300–500 MB | Background IDE process |
| **Headroom / OS page cache** | ~0.5 GB | Prevents thrashing |
| **Total** | **~5.4–6.5 GB** | Fits within 8 GB ✅ |

> [!TIP]
> Run Ollama as a **Windows host process** (not inside Docker) to avoid Docker VM overhead on VRAM passthrough. NVIDIA Container Toolkit for Windows WSL2 is experimental on GTX 1650 — host-based Ollama is more reliable and uses less RAM.

**Resource Optimization Strategies:**

1. **Selective service startup:** Add Docker Compose profiles:
   - `docker compose --profile core up` → starts only `postgres` + `redis` + `backend`
   - `docker compose --profile full up` → adds `frontend` + `prometheus`
   - Ollama always runs as a host process, not in Docker

2. **PostgreSQL tuning for 384 MB:**
   ```
   shared_buffers = 128MB
   work_mem = 4MB
   maintenance_work_mem = 32MB
   max_connections = 20
   effective_cache_size = 256MB
   ```

3. **Redis memory cap:** `--maxmemory 128mb` with LRU eviction. Telemetry WAL buffer entries have 5-minute TTL to prevent unbounded growth.

4. **Backend startup:** Load ML models lazily (on first prediction request), not at startup. This prevents 512 MB being allocated before it is needed.

### 3.7 Database Storage Estimates

| Data Volume | Estimated Storage |
|---|---|
| 5,000 synthetic training executions | ~50 MB |
| 100K telemetry events (JSONB avg 1.5KB each) | ~150 MB |
| pgvector embeddings (384-dim float32, MiniLM, 10K) | ~15 MB |
| Model artifacts (XGBoost + Isolation Forest, 3 versions) | ~30 MB |
| **Total at MVP scale** | **~250 MB** |

**Growth rate estimate:** At 10 agent executions/hour × 30 telemetry events/execution = 300 events/hour → 100K events in ~14 days of active development use.

---

## 4. Local Setup Requirements

### 4.1 Required Tools

| Tool | Minimum Version | Installation |
|---|---|---|
| Docker Desktop | 4.29+ | https://www.docker.com/products/docker-desktop |
| Python | 3.11+ | https://www.python.org/downloads/ |
| Node.js | 20 LTS+ | https://nodejs.org/ |
| Git | 2.40+ | https://git-scm.com/ |
| NVIDIA Drivers | 525+ | https://www.nvidia.com/drivers — required for CUDA 12 on GTX 1650 |
| Ollama | 0.3+ | https://ollama.com/ — install as Windows host application, NOT in Docker |

> **WSL2 Note:** WSL2 is NOT required. Ollama runs natively on Windows. Docker Desktop should use the WSL2 backend for performance, but Ollama must remain on the Windows host to reliably access the GTX 1650 GPU.

### 4.2 Ollama Setup (Windows Host)

```bash
# 1. Install Ollama for Windows from https://ollama.com/download
# 2. Verify GPU detection
nvidia-smi  # should show GTX 1650

# 3. Pull primary RCA model (MVP)
ollama pull qwen2.5:1.5b-instruct-q4_K_M
# Expected size: ~954 MB download; ~900 MB VRAM when loaded

# 4. Optional: pull experimental model (only if 3B fits in your available VRAM budget)
# ollama pull qwen2.5:3b-instruct-q4_K_M
# Expected size: ~1.9 GB download; ~2.0 GB VRAM when loaded

# 5. Verify GPU offloading
ollama run qwen2.5:1.5b-instruct-q4_K_M "List 3 reasons a tool call might time out. Respond in JSON."
# Check Ollama log output for: "offloaded NN/NN GPU layers" (fully on GPU = good)

# 6. Set environment variables in .env
# OLLAMA_BASE_URL=http://localhost:11434
# OLLAMA_RCA_MODEL=qwen2.5:1.5b-instruct-q4_K_M
```

**CPU Fallback Test:**
```bash
# Test that system still functions when Ollama is on CPU
# Stop Ollama, disable GPU in Ollama env:
set CUDA_VISIBLE_DEVICES=-1
ollama serve
ollama run qwen2.5:1.5b-instruct-q4_K_M "hello"
# Should still work, just slower (~8-15 tokens/sec)
```

### 4.3 Environment Variables and Secrets Management

All secrets and environment-specific config live in `.env` files. **These files must never be committed to git.**

```
.env               # Local development overrides (gitignored)
.env.example       # Template with all required keys, no real values (committed)
.env.test          # Test-specific overrides (no real secrets, committed)
```

**Core environment variables:**

```bash
# Database
DATABASE_URL=postgresql+asyncpg://user:password@localhost:5432/ragplatform
REDIS_URL=redis://localhost:6379/0

# Auth
SECRET_KEY=<generate with: python -c "import secrets; print(secrets.token_hex(32))">
JWT_ALGORITHM=HS256
ACCESS_TOKEN_EXPIRE_MINUTES=60

# Ollama (host process, NOT Docker)
OLLAMA_BASE_URL=http://localhost:11434
OLLAMA_RCA_MODEL=qwen2.5:1.5b-instruct-q4_K_M
OLLAMA_RCA_MODEL_EXPERIMENTAL=qwen2.5:3b-instruct-q4_K_M
OLLAMA_CONTEXT_LENGTH=2048
OLLAMA_MAX_LOADED_MODELS=1
OLLAMA_NUM_PARALLEL=1

# Embeddings (CPU-based, no Ollama)
EMBEDDING_MODEL=all-MiniLM-L6-v2
EMBEDDING_DEVICE=cpu

# Optional: Gemini API (enhanced RCA — set USE_GEMINI_FOR_RCA=true to enable)
GEMINI_API_KEY=<your key>
USE_GEMINI_FOR_RCA=false

# Observability
OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4317
PROMETHEUS_ENABLED=true

# Application
ENVIRONMENT=development
LOG_LEVEL=INFO
ALLOWED_ORIGINS=http://localhost:5173
```

**Secret rotation policy:** Rotate `SECRET_KEY` on credential exposure. All JWT tokens issued with the old key become invalid immediately — by design.

---

## 5. Cost Analysis

### 5.1 Zero-Cost Local Mode

When running fully locally:

| Component | Cost |
|---|---|
| PostgreSQL (Docker) | $0 |
| Redis (Docker) | $0 |
| Ollama (local LLM) | $0 |
| Prometheus + Grafana (Docker) | $0 |
| GitHub Actions (public repo) | $0 |
| **Total monthly cost** | **$0** |

### 5.2 Optional Paid Enhancement: Gemini API

| Feature Unlocked | Gemini API Impact |
|---|---|
| Richer RCA narrative generation | Better multi-step reasoning over evidence chains |
| Cross-execution failure pattern synthesis | Summarize N failure reports into themes |
| Natural language query on telemetry | "Show me all failures related to tool X in the last week" |

**Cost estimate:** At 100 RCA requests/day using `gemini-1.5-flash`:
- ~1,000 input tokens + 500 output tokens per request
- ~100 × 1,500 tokens/day = 150K tokens/day
- At $0.075/1M tokens input, $0.30/1M tokens output: **~$0.06/day (~$1.80/month)**

**Integration:** Set `USE_GEMINI_FOR_RCA=true` and provide `GEMINI_API_KEY`. The RCA service automatically routes to Gemini when enabled, with Ollama as fallback.

### 5.3 Estimated DB Storage Growth Rate

| Scenario | Events/Day | Storage Growth/Day | Storage Growth/Month |
|---|---|---|---|
| Light dev (5 executions/hr) | 6,000 | ~12 MB | ~360 MB |
| Active use (20 executions/hr) | 24,000 | ~48 MB | ~1.4 GB |
| Load testing (100 executions/hr) | 120,000 | ~240 MB | ~7 GB |

---

## 6. Dependency Version Pinning Policy

All Python dependencies must be pinned in `requirements.txt` using `==` for direct dependencies:

```
fastapi==0.111.0
pydantic==2.7.4
sqlalchemy==2.0.30
...
```

Use `pip-compile` (from `pip-tools`) to generate a fully-resolved `requirements.lock` file for reproducible installs.

Frontend dependencies are pinned in `package-lock.json` (committed to git).

## 7. Upgrade Policy

| Category | Upgrade Trigger |
|---|---|
| Security patches | Within 7 days of CVE disclosure |
| Minor versions | Quarterly review |
| Major versions | Planned sprint; requires TECH_STACK.md update |
| LangGraph | Follow 0.x releases closely; breaking changes expected |
| Ollama | Update when new required model format is released |

### Security Dependencies (`Task 1.7.0`)
| Package | Version | Category | Justification | Alternatives Considered | Why Rejected |
|---|---|---|---|---|---|
| `argon2-cffi` | `23.1.0` | Security / Auth | Memory-hard Argon2id password hashing with per-user salts | `bcrypt` via `passlib` | `passlib` is unmaintained and lacks modern Argon2id defaults |
