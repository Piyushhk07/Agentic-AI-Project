# AGENTS.md — AI Coding Agent Instructions
## Agentic AI Failure Prediction & Self-Healing Platform

> **Purpose:** This file governs how any AI coding assistant (Antigravity, GitHub Copilot, Cursor, etc.)  
> must behave when working on this codebase. Read it in full before making any changes.  
> **Authority:** These rules are binding. When in doubt, ask — do not guess.

---

## 1. Project Overview

This system is a **production-grade AI reliability platform** that sits between AI agent deployments and their execution environment. It instruments AI agent runs to collect structured telemetry (tool calls, execution steps, latencies, errors), ingests those events into a time-aware data pipeline, and applies a layered ML stack — baseline anomaly detection (IsolationForest, CPU-only), tabular classification (XGBoost, CPU-only), and optional sequential pattern models (PyTorch LSTM, GPU research extension) — to predict failures before they materialize or immediately upon occurrence. When a failure probability exceeds a configured threshold, the platform triggers an agentic Root Cause Analysis (RCA) workflow orchestrated via LangGraph: it queries telemetry, performs semantic similarity search over historical failures (pgvector + PostgreSQL with CPU-based `all-MiniLM-L6-v2` embeddings), optionally calls a local LLM (**Ollama / `qwen2.5:1.5b-instruct-q4_K_M`**, 2048-token context, one concurrent request, running on NVIDIA GTX 1650 or CPU fallback) to generate a human-readable diagnosis grounded in evidence, and proposes one or more recovery strategies — ranging from automated retries and tool substitutions to human-escalated interventions — which are executed, logged to an immutable audit trail, and verified. The entire platform is observable via OpenTelemetry traces, Prometheus metrics, and a React/TypeScript dashboard that surfaces real-time agent health, failure predictions, RCA reports, and recovery status.

> **Hardware Constraints (fixed):** GTX 1650 (4 GB VRAM) · 8 GB RAM · Intel Core i5 · Windows. All LLM and ML choices are calibrated to these constraints. Never introduce model recommendations that exceed 2 GB VRAM without explicit approval.

---

## 2. Directory Structure

```
/
├── backend/
│   ├── app/
│   │   ├── api/                  # FastAPI routers — one file per domain (agents.py, executions.py, ...)
│   │   │   ├── __init__.py
│   │   │   ├── agents.py
│   │   │   ├── executions.py
│   │   │   ├── telemetry.py
│   │   │   ├── predictions.py
│   │   │   ├── rca.py
│   │   │   ├── recovery.py
│   │   │   └── health.py
│   │   ├── core/                 # Cross-cutting concerns
│   │   │   ├── config.py         # pydantic-settings Settings class
│   │   │   ├── security.py       # JWT creation/verification, password hashing
│   │   │   ├── dependencies.py   # FastAPI Depends() factories (get_db, get_current_user, ...)
│   │   │   └── exceptions.py     # Custom exception classes and handlers
│   │   ├── db/
│   │   │   ├── models/           # SQLAlchemy ORM model files (one per table or domain)
│   │   │   ├── session.py        # AsyncEngine, AsyncSessionLocal, get_db()
│   │   │   └── base.py           # Declarative base, naming conventions
│   │   ├── services/             # All business logic lives here
│   │   │   ├── agents/
│   │   │   │   ├── __init__.py
│   │   │   │   ├── agent_service.py
│   │   │   │   └── README.md
│   │   │   ├── telemetry/
│   │   │   │   ├── __init__.py
│   │   │   │   ├── ingestion_service.py
│   │   │   │   ├── stream_consumer.py    # Redis Streams consumer
│   │   │   │   └── README.md
│   │   │   ├── prediction/
│   │   │   │   ├── __init__.py
│   │   │   │   ├── prediction_service.py
│   │   │   │   ├── feature_extractor.py
│   │   │   │   └── README.md
│   │   │   ├── rca/
│   │   │   │   ├── __init__.py
│   │   │   │   ├── rca_service.py
│   │   │   │   ├── evidence_collector.py
│   │   │   │   ├── llm_client.py         # Ollama / Gemini abstraction
│   │   │   │   └── README.md
│   │   │   ├── recovery/
│   │   │   │   ├── __init__.py
│   │   │   │   ├── recovery_service.py
│   │   │   │   ├── strategy_registry.py
│   │   │   │   └── README.md
│   │   │   └── observability/
│   │   │       ├── __init__.py
│   │   │       ├── metrics_service.py
│   │   │       ├── trace_service.py
│   │   │       └── README.md
│   │   ├── ml/                   # Model training, evaluation, inference wrappers
│   │   │   ├── __init__.py
│   │   │   ├── trainer.py
│   │   │   ├── evaluator.py
│   │   │   ├── inference.py
│   │   │   ├── feature_pipeline.py
│   │   │   └── model_registry.py
│   │   ├── orchestration/        # LangGraph agent workflow definitions
│   │   │   ├── __init__.py
│   │   │   ├── rca_graph.py      # LangGraph StateGraph for RCA
│   │   │   ├── recovery_graph.py
│   │   │   └── nodes/            # Individual LangGraph node functions
│   │   └── schemas/              # Pydantic request/response schemas
│   │       ├── __init__.py
│   │       ├── agent_schemas.py
│   │       ├── execution_schemas.py
│   │       ├── telemetry_schemas.py
│   │       ├── prediction_schemas.py
│   │       ├── rca_schemas.py
│   │       └── recovery_schemas.py
│   ├── tests/
│   │   ├── conftest.py           # Shared fixtures: test DB, async client, mock LLM
│   │   ├── unit/
│   │   │   ├── services/
│   │   │   └── ml/
│   │   ├── integration/
│   │   │   └── api/
│   │   └── ml/
│   │       └── test_model_quality.py   # F1/AUC threshold assertions
│   └── alembic/
│       ├── env.py
│       ├── script.py.mako
│       └── versions/             # Migration scripts — descriptive names required
├── frontend/
│   ├── src/
│   │   ├── components/           # Reusable UI components (PascalCase files)
│   │   │   ├── ui/               # Design system primitives
│   │   │   ├── charts/           # Recharts wrappers
│   │   │   └── layout/
│   │   ├── pages/                # Route-level page components
│   │   │   ├── DashboardPage.tsx
│   │   │   ├── ExecutionsPage.tsx
│   │   │   ├── RcaPage.tsx
│   │   │   └── RecoveryPage.tsx
│   │   ├── hooks/                # Custom React hooks
│   │   ├── api/                  # API client functions (typed, one file per domain)
│   │   │   ├── agents.ts
│   │   │   ├── executions.ts
│   │   │   ├── predictions.ts
│   │   │   └── rca.ts
│   │   └── types/                # TypeScript interfaces and enums
│   │       ├── agent.ts
│   │       ├── execution.ts
│   │       └── rca.ts
│   ├── public/
│   ├── index.html
│   ├── vite.config.ts
│   ├── tsconfig.json
│   └── tailwind.config.ts
├── ml/                           # Standalone experiments, notebooks, offline training
│   ├── notebooks/
│   ├── experiments/
│   └── datasets/
├── docker/                       # Per-service Dockerfiles
│   ├── Dockerfile.backend
│   ├── Dockerfile.frontend
│   └── Dockerfile.ollama         # Optional containerized Ollama (host process preferred on Win/GTX 1650)
├── scripts/                      # Utility scripts
│   ├── generate_seed_data.py
│   ├── run_migrations.sh
│   └── seed_db.py
├── docs/                         # Architecture diagrams, ADRs
│   ├── architecture.md
│   └── decisions/
├── docker-compose.yml
├── docker-compose.test.yml
├── .env.example
├── .gitignore
├── requirements.txt
├── requirements-dev.txt
├── TECH_STACK.md
├── AGENTS.md
├── PROJECT_SPEC.md
├── ARCHITECTURE.md
├── DATABASE_SCHEMA.md
└── API_DESIGN.md
```

---

## 3. Coding Standards — Python

These standards are enforced by `ruff` in CI. PRs with violations will not merge.

### 3.1 Style and Formatting

- **PEP 8** strictly enforced by `ruff`. Run `ruff check . --fix` and `ruff format .` before committing.
- **Max line length:** 100 characters. Configure in `pyproject.toml`:
  ```toml
  [tool.ruff]
  line-length = 100
  ```
- **No `import *`:** Every name must be explicitly imported. `ruff` rule `F403`/`F401` enforced.
- **Import order:** stdlib → third-party → local. `ruff` isort-compatible ordering.

### 3.2 Type Annotations

- **Required on every function signature** — parameters and return type.
- Use `from __future__ import annotations` at the top of every file for forward references.
- Use `typing` module types for complex signatures. Prefer built-in generics (`list[str]`, `dict[str, int]`) over `typing.List`, `typing.Dict` (Python 3.10+ syntax).
- Example:

  ```python
  from __future__ import annotations

  async def get_execution_by_id(
      execution_id: uuid.UUID,
      db: AsyncSession,
  ) -> ExecutionResponse | None:
      """Fetch a single execution record by its UUID.

      Args:
          execution_id: The UUID of the execution to retrieve.
          db: The async database session.

      Returns:
          ExecutionResponse if found, None otherwise.
      """
      ...
  ```

### 3.3 Docstrings

- **Required on all public functions, methods, and classes.**
- **Google style** (Args / Returns / Raises sections).
- Private functions (prefixed `_`) should still have docstrings if the logic is non-obvious.
- One-liner docstrings are acceptable for trivial getters/setters.

### 3.4 Async

- **All FastAPI route handlers must use `async def`.**
- All database calls must use `await` with `AsyncSession`.
- **Never use `time.sleep()`** in async code — use `await asyncio.sleep()`.
- **Never call sync I/O** (blocking file reads, `requests.get()`) inside an async function. Use `asyncio.to_thread()` or `httpx.AsyncClient`.

### 3.5 Pydantic Models

- **Always use v2 `model_config = ConfigDict(...)`** — never `class Config:`.
- Use `Field(...)` with `description=` for all API-facing schema fields (powers OpenAPI docs).
- Example:

  ```python
  from pydantic import BaseModel, ConfigDict, Field
  import uuid

  class ExecutionCreateRequest(BaseModel):
      model_config = ConfigDict(str_strip_whitespace=True, frozen=False)

      agent_id: uuid.UUID = Field(..., description="ID of the agent to execute")
      task_description: str = Field(..., min_length=1, max_length=2000)
  ```

---

## 4. Coding Standards — TypeScript

### 4.1 Compiler Settings

TypeScript `strict` mode is **always enabled** in `tsconfig.json`:

```json
{
  "compilerOptions": {
    "strict": true,
    "noImplicitAny": true,
    "strictNullChecks": true,
    "noUnusedLocals": true,
    "noUnusedParameters": true
  }
}
```

### 4.2 Type Safety

- **No `any` types.** Use `unknown` with type narrowing if the type is genuinely unknown.
- All API responses must be typed against interfaces defined in `src/types/`.
- Use `as const` for enum-like string literals rather than TypeScript enums.

### 4.3 Components

- **Functional components only.** No class components.
- All components must have explicitly typed `props` interfaces.
- Use named exports (not default exports) for all components.
- Example:

  ```tsx
  interface FailurePredictionCardProps {
    executionId: string;
    probability: number;
    riskCategory: 'LOW' | 'MEDIUM' | 'HIGH' | 'CRITICAL';
  }

  export function FailurePredictionCard({
    executionId,
    probability,
    riskCategory,
  }: FailurePredictionCardProps): JSX.Element {
    ...
  }
  ```

### 4.4 API Calls

- All API calls must live in `src/api/` modules — never inline in components.
- Use typed response schemas for all fetch calls.
- Use `AbortController` for cancellable requests in `useEffect` hooks.

---

## 5. Architecture Rules (CRITICAL)

These rules are **non-negotiable**. They exist to prevent the classes of bugs and security issues that have been identified as most likely to cause production incidents in this platform. Violating any of these rules requires a written justification in the PR description and explicit approval from the codebase owner.

### Rule 1 — No business logic in route handlers

Route handlers call services. That is their only job.

```python
# ✅ CORRECT
@router.post("/executions", response_model=ExecutionResponse)
async def create_execution(
    payload: ExecutionCreateRequest,
    execution_service: ExecutionService = Depends(get_execution_service),
) -> ExecutionResponse:
    return await execution_service.create_execution(payload)

# ❌ WRONG — business logic in handler
@router.post("/executions")
async def create_execution(payload: ExecutionCreateRequest, db: AsyncSession = Depends(get_db)):
    agent = await db.get(Agent, payload.agent_id)
    if not agent:
        raise HTTPException(404)
    execution = Execution(agent_id=payload.agent_id, ...)
    db.add(execution)
    await db.commit()
    return execution
```

### Rule 2 — No direct DB access from route handlers

All database interaction goes through the service layer.

### Rule 3 — No cross-service imports

Services in `services/prediction/` must not import from `services/rca/` or vice versa. Services communicate through well-defined interfaces (Pydantic schemas). If two services need to share logic, extract it to `app/core/` or a shared utility module.

### Rule 4 — No hardcoded configuration

Every value that could differ between environments (URLs, timeouts, model names, feature flags) must come from `app/core/config.py` which loads from environment variables via `pydantic-settings`.

```python
# ✅ CORRECT
from app.core.config import settings
model_name = settings.ollama_rca_model

# ❌ WRONG
model_name = "qwen2.5:1.5b"
```

### Rule 5 — ML predictions only through the ML pipeline

Predictions must go through `services/prediction/prediction_service.py` → `ml/inference.py`. No ad-hoc `model.predict()` calls in route handlers or other services.

### Rule 6 — All recovery actions must be audit-logged

Before executing any recovery action, insert a record into `audit_log`. After completion, update the record with the outcome. This is enforced in `recovery_service.py` and must not be bypassed.

### Rule 7 — LLM responses must be grounded in telemetry

An LLM-generated root cause diagnosis is **not valid** unless it references specific telemetry evidence (tool call IDs, step numbers, error messages) collected from the execution. The `rca_service.py` must pass evidence to the LLM prompt and validate that the response references at least one evidence item. Set `llm_assisted=True` only when this grounding check passes.

### Rule 8 — No secrets in git

`.env` files, model artifacts (`.pkl`, `.pt`, `.joblib`), API keys, and passwords must never be committed. The `.gitignore` enforces this, but agents must not add exceptions. The `.env.example` file contains only placeholder values.

### Rule 9 — Telemetry schema changes require migrations

Never alter the `telemetry_events` table, its JSONB payload structure expectations, or the `execution_steps` schema without creating an Alembic migration. Migrations must have a descriptive message:

```bash
# ✅ CORRECT
alembic revision --autogenerate -m "add_severity_index_to_telemetry_events"

# ❌ WRONG
alembic revision --autogenerate -m "update"
```

### Rule 10 — New dependencies require TECH_STACK.md entry

Before adding any new `pip install` or `npm install` dependency, add a row to the table in `TECH_STACK.md` with version, category, justification, alternatives considered, and why alternatives were rejected. This is reviewed in every PR.

---

## 6. Naming Conventions

| Item | Convention | Example |
|---|---|---|
| Python files | `snake_case.py` | `prediction_service.py` |
| Python classes | `PascalCase` | `FailurePredictionService` |
| Python functions and variables | `snake_case` | `get_failure_probability()` |
| Python constants | `UPPER_SNAKE_CASE` | `MAX_RETRY_ATTEMPTS = 3` |
| Database tables | `snake_case`, **plural** | `telemetry_events`, `audit_logs` |
| Database columns | `snake_case` | `failure_probability`, `created_at` |
| API endpoint paths | `kebab-case` | `/api/v1/rca-reports` |
| API query parameters | `snake_case` | `?agent_id=&risk_category=` |
| React component files | `PascalCase.tsx` | `FailurePredictionCard.tsx` |
| React component functions | `PascalCase` | `function FailurePredictionCard()` |
| TypeScript interface names | `PascalCase` | `interface ExecutionResponse` |
| TypeScript hooks | `camelCase` with `use` prefix | `useExecutionStream()` |
| Environment variables | `UPPER_SNAKE_CASE` | `OLLAMA_BASE_URL` |
| Alembic migration messages | `verb_noun_detail` | `add_hnsw_index_to_embeddings` |

---

## 7. Testing Requirements

### 7.1 Coverage Target

- **Minimum 80% code coverage** enforced in CI via `pytest --cov=app --cov-fail-under=80`.
- Coverage reports uploaded as CI artifacts on every push.
- Exclusions (marked `# pragma: no cover`) must be justified in a comment.

### 7.2 Test Categories

#### Unit Tests (`tests/unit/`)

- One test file per service module.
- Test all branches, edge cases, and error paths.
- **Mock all external dependencies:** database (use `AsyncMock`), Redis, Ollama, Gemini API.
- Tests must be fast (< 1s each).

```python
# Example: mocking the LLM client
@pytest.mark.asyncio
async def test_rca_service_generates_report_with_evidence(mock_llm_client, mock_db_session):
    mock_llm_client.generate.return_value = "Root cause: tool timeout in step 3 (tool_call_id=abc123)"
    service = RcaService(db=mock_db_session, llm_client=mock_llm_client)
    report = await service.diagnose(execution_id=uuid.uuid4())
    assert report.confidence > 0.5
    assert report.llm_assisted is True
    mock_llm_client.generate.assert_called_once()
```

#### Integration Tests (`tests/integration/`)

- Use `httpx.AsyncClient` with `app` as the ASGI transport — **no real server started**.
- Use a real test database (separate `DATABASE_URL` from `.env.test`) with migrations applied.
- Each test function gets a clean transaction (rollback after each test via fixture).
- **Never make real Ollama or Gemini API calls** — patch `llm_client` at the service layer.

```python
@pytest.mark.asyncio
async def test_create_execution_returns_201(async_client: AsyncClient, auth_headers: dict):
    response = await async_client.post(
        "/api/v1/executions",
        json={"agent_id": str(agent_id), "task_description": "run analysis"},
        headers=auth_headers,
    )
    assert response.status_code == 201
    data = response.json()
    assert "execution_id" in data
```

#### ML Quality Tests (`tests/ml/`)

- Load a frozen test dataset and assert model quality thresholds:

```python
def test_xgboost_classifier_f1_above_threshold():
    model = load_model("ml/artifacts/xgboost_v1.joblib")
    X_test, y_test = load_test_dataset()
    y_pred = model.predict(X_test)
    f1 = f1_score(y_test, y_pred, average="weighted")
    assert f1 >= 0.75, f"Model F1 {f1:.3f} below required threshold 0.75"
```

### 7.3 Test Fixtures (`conftest.py`)

The root `conftest.py` must provide:
- `async_client`: `AsyncClient` configured against the test app
- `db_session`: transactional `AsyncSession` that rolls back after each test
- `auth_headers`: valid JWT headers for an authenticated test user
- `mock_llm_client`: patched LLM client returning controllable responses
- `override_settings`: fixture to temporarily override `Settings` values

---

## 8. Security Requirements

### 8.1 Secrets and PII

- **Never log** API keys, JWT tokens, passwords, or any user PII.
- Use `SecretStr` from Pydantic for all secret config values — they are redacted in `repr()`.
- Mask sensitive fields in structured logging:

  ```python
  logger.info("User authenticated", extra={"user_id": user_id})  # ✅
  logger.info("User authenticated", extra={"token": token})       # ❌
  ```

### 8.2 Input Validation

- **All inputs validated at the Pydantic schema layer** before entering service functions.
- Never use raw `request.body()` parsing without a Pydantic model.
- Validate UUIDs, enums, and string lengths in schemas — do not re-validate in services.

### 8.3 Tool Execution Allowlist

The LangGraph RCA and recovery agents may invoke tools (bash commands, API calls). Every tool invocation must check the requested tool name against `ALLOWED_TOOLS` defined in `app/core/config.py`. Reject unlisted tools with a `ToolNotAllowedError` — do not execute them.

```python
ALLOWED_TOOLS: frozenset[str] = frozenset({
    "query_telemetry",
    "search_similar_failures",
    "execute_retry_strategy",
    "notify_on_call",
})
```

### 8.4 High-Risk Recovery Actions

Recovery actions where `risk_level == "HIGH"` **must have a non-null `human_approval_id`** before the recovery service executes them. The API must return `HTTP 202 Accepted` with a `pending_approval` status and block execution until the approval record is created.

### 8.5 Rate Limiting

Apply rate limiting to all public (unauthenticated) endpoints using `slowapi`:
- `/api/v1/health`: 60 requests/minute
- `/api/v1/auth/token`: 10 requests/minute (brute-force protection)
- All other public endpoints: 30 requests/minute

Authenticated endpoints: 300 requests/minute per user.

---

## 9. Dependency Rules

1. **Justify every new dependency in `TECH_STACK.md`** before adding it (see Architecture Rule #10).
2. **Prefer the Python standard library** for simple tasks — do not add a package for something `pathlib`, `datetime`, `json`, or `itertools` can handle.
3. **No duplicate functionality.** Examples:
   - If `httpx` is installed, do not add `requests`.
   - If `pydantic-settings` is installed, do not add `python-dotenv`.
   - If `ruff` is installed, do not add `black`, `flake8`, or `isort` separately.
4. **Pin all versions** in `requirements.txt` using `==`. Use `pip-compile` to resolve transitive deps.
5. **Separate dev dependencies** in `requirements-dev.txt`: pytest, ruff, httpx (test), coverage.

---

## 10. Documentation Requirements

### 10.1 Service README files

Every new service directory under `services/` must contain a `README.md` with:
- What the service does (1 paragraph)
- Public interface (key functions/classes)
- Configuration variables it consumes
- Known limitations or gotchas

### 10.2 Database Migrations

- Every migration must have a **descriptive `--message`** (see Rule #9 example).
- Migrations must be **reversible** (`downgrade()` must undo `upgrade()` exactly).
- Never squash migration history — keep all revision files.

### 10.3 ML Experiments

All training runs must be logged with:
- Input dataset hash (or version tag)
- Hyperparameters used
- Evaluation metrics (F1, AUC-ROC, precision, recall)
- Model artifact path
- Python and library versions

Use the `ml/experiments/` directory and a structured `experiment_log.jsonl` file (or MLflow if added later — justify in TECH_STACK.md first).

### 10.4 API Changes

Any change to request/response schemas, new endpoints, or deprecated endpoints must update `API_DESIGN.md` in the same PR. No API change merges without a documentation update.

---

## 11. Scope Rules

These rules prevent the most common sources of "it was working before" regressions:

1. **Do not modify modules outside the scope of your current task.** If you are implementing `prediction_service.py`, do not refactor `telemetry_service.py` even if you see improvements.

2. **Do not refactor working code while implementing new features.** Refactors are separate PRs with their own tests.

3. **Do not add UI features before the backend API endpoint is implemented and tested.** Frontend work on a feature begins only after the corresponding API endpoint has passing integration tests.

4. **Do not change Alembic migration files that have already been applied** to any environment. Create a new migration instead.

5. **Do not alter the LangGraph graph structure** (nodes, edges, state schema) without updating `docs/architecture.md` and reviewing with the team. Graph changes affect the entire prediction-RCA-recovery pipeline.

---

## 12. How to Work on This Codebase (AI Agent Checklist)

Before writing any code, answer these questions:

- [ ] Have I read the relevant section of `ARCHITECTURE.md` for this feature?
- [ ] Have I read the `DATABASE_SCHEMA.md` for any tables I will touch?
- [ ] Is this a new dependency? → Update `TECH_STACK.md` first.
- [ ] Will I modify the telemetry schema? → Write the Alembic migration first.
- [ ] Does this feature involve an LLM call? → Ensure telemetry grounding (Rule #7).
- [ ] Does this feature involve a recovery action? → Ensure audit logging (Rule #6).
- [ ] Have I added tests for every new service function?
- [ ] Have I mocked all LLM and external API calls in tests?
- [ ] Does my code pass `ruff check . && ruff format --check .`?
- [ ] Have I updated `API_DESIGN.md` if I changed any endpoints?

---

*This file is maintained by the project lead. AI agents must not modify AGENTS.md itself without explicit instruction.*
