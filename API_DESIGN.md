# API Design Specification
## Agentic AI Failure Prediction & Self-Healing Platform

> **Document Type:** API Design Specification  
> **Version:** 1.0.0  
> **Status:** Draft  
> **Authors:** Platform Engineering Team

---

## Table of Contents

1. [API Versioning Strategy](#1-api-versioning-strategy)
2. [Authentication & Authorization](#2-authentication--authorization)
3. [Base URL Structure](#3-base-url-structure)
4. [REST Endpoint Catalog](#4-rest-endpoint-catalog)
   - [4.1 Agent Management](#41-agent-management)
   - [4.2 Execution Management](#42-execution-management)
   - [4.3 Telemetry](#43-telemetry)
   - [4.4 Failure Prediction](#44-failure-prediction)
   - [4.5 Root Cause Analysis](#45-root-cause-analysis)
   - [4.6 Recovery](#46-recovery)
   - [4.7 Analytics](#47-analytics)
   - [4.8 Model Management](#48-model-management)
   - [4.9 Admin](#49-admin)
5. [WebSocket Endpoint](#5-websocket-endpoint)
6. [Internal Service Communication](#6-internal-service-communication)
7. [Error Response Standard](#7-error-response-standard)
8. [Rate Limiting Strategy](#8-rate-limiting-strategy)
9. [Pagination Standard](#9-pagination-standard)
10. [OpenAPI/Swagger Generation Plan](#10-openapiswagger-generation-plan)

---

## 1. API Versioning Strategy

### Version Scheme

The API follows **Semantic Versioning 2.0.0** (MAJOR.MINOR.PATCH) for the API contract:

- **MAJOR** (v1, v2): Breaking changes — removed fields, changed types, restructured endpoints.
- **MINOR**: New endpoints or optional fields added in a backward-compatible manner.
- **PATCH**: Bug fixes, clarifications, non-breaking schema relaxations.

### URL-Based Versioning

All public API endpoints are prefixed with the **major version**:

```
/api/v1/...
```

Minor and patch versions are communicated via the `API-Version` response header:

```
API-Version: 1.3.2
```

### Deprecation Policy

- Deprecated endpoints return `Deprecation: true` and `Sunset: <date>` response headers.
- A minimum **6-month** sunset window is provided before an endpoint is removed.
- Clients are notified via the `X-API-Deprecation-Notice` response header with a human-readable message.

### Internal Version Contract

Internal service-to-service calls use the same `/api/v1/` prefix but are authenticated with service tokens (not user JWT). Internal services **must** specify `X-Service-Version` header matching their deployed version for compatibility checks.

---

## 2. Authentication & Authorization

### 2.1 Authentication Methods

**Two authentication schemes are supported:**

#### A. JWT Bearer Token (Human users, dashboard)

```
Authorization: Bearer <jwt_token>
```

JWT tokens are issued by the `/api/v1/auth/login` endpoint. Claims structure:

```json
{
  "sub": "user_id",
  "email": "user@example.com",
  "role": "ADMIN | ENGINEER | VIEWER",
  "iat": 1700000000,
  "exp": 1700003600,
  "jti": "unique_token_id"
}
```

- Access token TTL: **1 hour**
- Refresh token TTL: **7 days** (stored as HttpOnly cookie)
- Algorithm: **HS256** (MVP); upgrade path to RS256 for multi-service

#### B. API Key (Agent clients, automated pipelines)

```
X-API-Key: <api_key>
```

API keys are created via the Admin API and stored as SHA-256 hashes in PostgreSQL. Each key is associated with a role and an optional `agent_id` scope. API keys do not expire by default but can be revoked.

### 2.2 Role-Based Access Control (RBAC)

| Role | Description | Permissions |
|---|---|---|
| `ADMIN` | Platform administrators | Full access: all CRUD, user management, audit logs, model upload |
| `ENGINEER` | AI engineers building and debugging agents | Read/write agents & executions; read predictions, RCA, recovery; approve recovery actions |
| `VIEWER` | Read-only dashboard access | Read-only: agents, executions, predictions, analytics |
| `AGENT` | Automated agent clients (API key only) | Submit telemetry, start executions, read own execution state |

### 2.3 Endpoint Auth Matrix

Each endpoint definition below specifies the minimum required role. ADMIN can always call anything an ENGINEER can; ENGINEER can call anything a VIEWER can.

---

## 3. Base URL Structure

```
Production:  https://api.agentic-platform.internal/api/v1
Development: http://localhost:8000/api/v1
Staging:     https://staging-api.agentic-platform.internal/api/v1
```

**WebSocket:**
```
Production:  wss://api.agentic-platform.internal/ws
Development: ws://localhost:8000/ws
```

**Swagger UI:** `http://localhost:8000/docs`  
**ReDoc:** `http://localhost:8000/redoc`  
**OpenAPI JSON:** `http://localhost:8000/openapi.json`

---

## 4. REST Endpoint Catalog

> **Convention:** All request/response bodies are `application/json`. Timestamps are ISO 8601 (UTC). UUIDs are v4. Pagination is described in §9.

---

### 4.1 Agent Management

#### `POST /api/v1/agents` — Create Agent

**Auth:** ENGINEER, ADMIN

**Request Body:**
```json
{
  "name": "document-summarizer-v2",
  "type": "RAG | TOOL_CALLING | PLANNING | CUSTOM",
  "description": "Summarises uploaded documents using RAG pipeline",
  "config": {
    "model": "qwen2.5:1.5b-instruct-q4_K_M",
    "tool_timeout_ms": 30000,
    "max_steps": 50,
    "checkpoint_interval_steps": 5,
    "output_schema": {
      "type": "object",
      "required": ["summary", "confidence"],
      "properties": {
        "summary": { "type": "string" },
        "confidence": { "type": "number" }
      }
    },
    "tools": ["search_web", "read_file", "query_db"],
    "fallback_models": ["qwen2.5:3b-instruct-q4_K_M", "gemini-flash"],
    "recovery_budget_tokens": 10000,
    "approval_timeout_minutes": 10
  },
  "tags": ["nlp", "rag", "production"]
}
```

**Response `201`:**
```json
{
  "agent_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
  "name": "document-summarizer-v2",
  "type": "RAG",
  "description": "Summarises uploaded documents using RAG pipeline",
  "config": { "...": "..." },
  "tags": ["nlp", "rag", "production"],
  "created_at": "2024-01-15T10:30:00Z",
  "updated_at": "2024-01-15T10:30:00Z"
}
```

**Error Codes:** `AGENT_NAME_CONFLICT` (409), `INVALID_CONFIG` (422), `TOOL_NOT_REGISTERED` (422)

---

#### `GET /api/v1/agents/{agent_id}` — Get Agent

**Auth:** VIEWER, ENGINEER, ADMIN

**Response `200`:**
```json
{
  "agent_id": "uuid",
  "name": "string",
  "type": "string",
  "description": "string",
  "config": {},
  "tags": [],
  "created_at": "ISO8601",
  "updated_at": "ISO8601"
}
```

**Error Codes:** `AGENT_NOT_FOUND` (404)

---

#### `PUT /api/v1/agents/{agent_id}` — Update Agent

**Auth:** ENGINEER, ADMIN

**Request Body:** Same shape as POST, all fields optional except at least one must be present.

**Response `200`:** Updated agent object (same schema as GET).

**Error Codes:** `AGENT_NOT_FOUND` (404), `INVALID_CONFIG` (422), `AGENT_NAME_CONFLICT` (409)

---

#### `DELETE /api/v1/agents/{agent_id}` — Delete Agent

**Auth:** ADMIN

**Response `204`:** No body.

**Error Codes:** `AGENT_NOT_FOUND` (404), `AGENT_HAS_ACTIVE_EXECUTIONS` (409)

---

#### `GET /api/v1/agents` — List Agents

**Auth:** VIEWER, ENGINEER, ADMIN

**Query Params:** `type`, `tags` (comma-separated), `page` (int), `page_size` (int, max 100)

**Response `200`:**
```json
{
  "items": [ { "...agent object..." } ],
  "total": 42,
  "page": 1,
  "page_size": 20
}
```

---

#### `GET /api/v1/agents/{agent_id}/health` — Get Agent Health

**Auth:** VIEWER, ENGINEER, ADMIN

**Response `200`:**
```json
{
  "agent_id": "uuid",
  "health_status": "HEALTHY | DEGRADED | UNHEALTHY | UNKNOWN",
  "last_execution_id": "uuid",
  "last_execution_status": "COMPLETED | FAILED | RUNNING",
  "success_rate_7d": 0.94,
  "avg_latency_ms_7d": 2340,
  "failure_rate_7d": 0.06,
  "active_executions": 2,
  "circuit_breaker_state": "CLOSED | OPEN | HALF_OPEN",
  "last_failure_type": "tool_timeout",
  "evaluated_at": "ISO8601"
}
```

**Error Codes:** `AGENT_NOT_FOUND` (404)

---

### 4.2 Execution Management

#### `POST /api/v1/executions` — Start Execution

**Auth:** ENGINEER, ADMIN, AGENT

**Request Body:**
```json
{
  "agent_id": "uuid",
  "task": {
    "task_id": "optional-client-provided-id",
    "objective": "Summarise the uploaded document and extract key entities",
    "input_data": {
      "document_url": "https://...",
      "language": "en"
    },
    "output_schema_override": null
  },
  "config_override": {
    "model": "qwen2.5:1.5b-instruct-q4_K_M",
    "max_steps": 30
  },
  "idempotency_key": "client-generated-uuid"
}
```

**Response `202`:**
```json
{
  "execution_id": "uuid",
  "agent_id": "uuid",
  "task_id": "uuid",
  "status": "QUEUED",
  "started_at": "ISO8601",
  "estimated_completion_at": null,
  "stream_url": "ws://host/ws/executions/{execution_id}/stream"
}
```

**Error Codes:** `AGENT_NOT_FOUND` (404), `AGENT_UNAVAILABLE` (503), `IDEMPOTENCY_CONFLICT` (409), `INVALID_INPUT` (422)

---

#### `GET /api/v1/executions/{execution_id}` — Get Execution

**Auth:** VIEWER, ENGINEER, ADMIN, AGENT (own executions only)

**Response `200`:**
```json
{
  "execution_id": "uuid",
  "agent_id": "uuid",
  "task_id": "uuid",
  "status": "QUEUED | RUNNING | COMPLETED | FAILED | CANCELLED | ROLLED_BACK | AWAITING_APPROVAL",
  "started_at": "ISO8601",
  "completed_at": "ISO8601 | null",
  "duration_ms": 45200,
  "outcome": {
    "summary": "...",
    "confidence": 0.92
  },
  "error_message": "null | string",
  "step_count": 12,
  "tool_calls_count": 7,
  "tokens_used": 8420,
  "recovery_attempts": 1,
  "current_checkpoint_step": 10
}
```

**Error Codes:** `EXECUTION_NOT_FOUND` (404)

---

#### `GET /api/v1/executions` — List Executions

**Auth:** VIEWER, ENGINEER, ADMIN

**Query Params:** `agent_id` (uuid), `status` (enum), `started_after` (ISO8601), `started_before` (ISO8601), `page`, `page_size` (max 100)

**Response `200`:**
```json
{
  "items": [ { "...execution summary object..." } ],
  "total": 150,
  "page": 1,
  "page_size": 20
}
```

---

#### `POST /api/v1/executions/{execution_id}/cancel` — Cancel Execution

**Auth:** ENGINEER, ADMIN

**Request Body:** `{ "reason": "string" }` (optional)

**Response `200`:**
```json
{
  "execution_id": "uuid",
  "status": "CANCELLED",
  "cancelled_at": "ISO8601",
  "reason": "string | null"
}
```

**Error Codes:** `EXECUTION_NOT_FOUND` (404), `EXECUTION_ALREADY_TERMINAL` (409)

---

### 4.3 Telemetry

#### `POST /api/v1/telemetry/events` — Post Telemetry Event

**Auth:** AGENT, ENGINEER, ADMIN

**Request Body:**
```json
{
  "execution_id": "uuid",
  "event_type": "STEP_STARTED | STEP_COMPLETED | TOOL_CALL | LLM_CALL | ERROR | HEARTBEAT | METRIC",
  "severity": "DEBUG | INFO | WARNING | ERROR | CRITICAL",
  "payload": {
    "step_number": 7,
    "tool_name": "search_web",
    "latency_ms": 1240,
    "token_count": 512,
    "retry_count": 0,
    "error_code": null,
    "custom_fields": {}
  },
  "created_at": "ISO8601"
}
```

**Response `201`:**
```json
{
  "event_id": "uuid",
  "execution_id": "uuid",
  "accepted_at": "ISO8601"
}
```

**Error Codes:** `EXECUTION_NOT_FOUND` (404), `INVALID_EVENT_TYPE` (422), `INVALID_PAYLOAD` (422)

> **Note:** This endpoint accepts batched events via `POST /api/v1/telemetry/events/batch` with body `{ "events": [ {...}, {...} ] }` (max 100 per batch).

---

#### `GET /api/v1/executions/{execution_id}/trace` — Get Execution Trace

**Auth:** VIEWER, ENGINEER, ADMIN

**Query Params:** `cursor` (string, for cursor-based pagination), `limit` (int, max 500), `event_type` (filter), `severity` (filter)

**Response `200`:**
```json
{
  "execution_id": "uuid",
  "events": [
    {
      "event_id": "uuid",
      "event_type": "TOOL_CALL",
      "severity": "INFO",
      "payload": {},
      "created_at": "ISO8601"
    }
  ],
  "next_cursor": "base64-encoded-cursor | null",
  "has_more": true
}
```

**Error Codes:** `EXECUTION_NOT_FOUND` (404), `INVALID_CURSOR` (400)

---

#### `GET /api/v1/executions/{execution_id}/steps` — Get Execution Steps

**Auth:** VIEWER, ENGINEER, ADMIN

**Query Params:** `page`, `page_size` (max 50)

**Response `200`:**
```json
{
  "execution_id": "uuid",
  "steps": [
    {
      "step_id": "uuid",
      "step_number": 1,
      "step_type": "tool | llm",
      "input": "...",
      "output": "...",
      "latency_ms": 1200,
      "started_at": "ISO8601",
      "tool_calls": [
        {
          "tool_call_id": "uuid",
          "tool_name": "search_web",
          "arguments": {},
          "response": {},
          "latency_ms": 980,
          "success": true,
          "error_message": null,
          "called_at": "ISO8601"
        }
      ]
    }
  ],
  "total": 12,
  "page": 1,
  "page_size": 20
}
```

**Error Codes:** `EXECUTION_NOT_FOUND` (404)

---

### 4.4 Failure Prediction

#### `GET /api/v1/executions/{execution_id}/prediction` — Get Prediction for Execution

**Auth:** VIEWER, ENGINEER, ADMIN

**Response `200`:**
```json
{
  "prediction_id": "uuid",
  "execution_id": "uuid",
  "failure_probability": 0.73,
  "risk_category": "LOW | MEDIUM | HIGH | CRITICAL",
  "risk_factors": [
    { "factor": "high_retry_count", "contribution": 0.31 },
    { "factor": "latency_spike", "contribution": 0.25 },
    { "factor": "context_near_limit", "contribution": 0.17 }
  ],
  "features_used": {
    "retry_count": 3,
    "avg_latency_ms": 8900,
    "token_utilisation_pct": 0.88,
    "tool_error_rate": 0.14
  },
  "model_version": "xgboost-v1.3.2",
  "predicted_at": "ISO8601",
  "recommendation": "Monitor closely; consider pre-emptive context compression"
}
```

**Error Codes:** `EXECUTION_NOT_FOUND` (404), `PREDICTION_NOT_AVAILABLE` (404)

---

#### `GET /api/v1/agents/{agent_id}/predictions` — Get Prediction History

**Auth:** VIEWER, ENGINEER, ADMIN

**Query Params:** `start_date`, `end_date`, `risk_category`, `page`, `page_size`

**Response `200`:**
```json
{
  "agent_id": "uuid",
  "predictions": [
    {
      "prediction_id": "uuid",
      "execution_id": "uuid",
      "failure_probability": 0.73,
      "risk_category": "HIGH",
      "model_version": "xgboost-v1.3.2",
      "predicted_at": "ISO8601",
      "actual_outcome": "FAILED | COMPLETED | null"
    }
  ],
  "total": 89,
  "page": 1,
  "page_size": 20
}
```

---

#### `POST /api/v1/models/prediction/retrain` — Post Retrain Trigger

**Auth:** ADMIN, ENGINEER

**Request Body:**
```json
{
  "reason": "Weekly scheduled retraining",
  "data_window_days": 30,
  "model_type": "failure_prediction | rca | anomaly_detection",
  "hyperparameter_override": {
    "n_estimators": 200,
    "max_depth": 6
  }
}
```

**Response `202`:**
```json
{
  "job_id": "uuid",
  "model_type": "failure_prediction",
  "status": "QUEUED",
  "triggered_by": "user_id",
  "triggered_at": "ISO8601",
  "estimated_completion_minutes": 15
}
```

**Error Codes:** `RETRAIN_ALREADY_RUNNING` (409), `INSUFFICIENT_TRAINING_DATA` (422)

---

### 4.5 Root Cause Analysis

#### `GET /api/v1/executions/{execution_id}/rca` — Get RCA Report

**Auth:** VIEWER, ENGINEER, ADMIN

**Response `200`:**
```json
{
  "report_id": "uuid",
  "execution_id": "uuid",
  "failure_type": "tool_timeout",
  "root_cause_description": "Tool 'search_web' exceeded timeout threshold (31,500 ms vs limit 30,000 ms) on step 7. Three consecutive retries also timed out, suggesting external service degradation.",
  "evidence_list": [
    {
      "field": "tool_calls[6].latency_ms",
      "value": 31500,
      "significance": "Exceeds tool_timeout_ms threshold of 30000"
    },
    {
      "field": "execution_steps[6].step_type",
      "value": "tool",
      "significance": "Confirms the failure occurred in a tool step"
    }
  ],
  "confidence": 0.96,
  "recommended_action": "exponential_backoff",
  "rule_matched": "RULE_TOOL_TIMEOUT",
  "llm_assisted": false,
  "llm_confidence": null,
  "diagnosed_at": "ISO8601"
}
```

**Error Codes:** `EXECUTION_NOT_FOUND` (404), `RCA_NOT_AVAILABLE` (404)

---

#### `POST /api/v1/executions/{execution_id}/rca` — Post Manual RCA Trigger

**Auth:** ENGINEER, ADMIN

**Request Body:**
```json
{
  "force_llm": true,
  "evidence_window_events": 100,
  "notes": "Engineer suspects rate limiting from third-party API"
}
```

**Response `202`:**
```json
{
  "report_id": "uuid",
  "execution_id": "uuid",
  "status": "PROCESSING",
  "triggered_by": "user_id",
  "triggered_at": "ISO8601"
}
```

The completed report is available via `GET /api/v1/executions/{execution_id}/rca` once processing completes (poll or use WebSocket stream for real-time updates).

**Error Codes:** `EXECUTION_NOT_FOUND` (404), `RCA_ALREADY_RUNNING` (409)

---

### 4.6 Recovery

#### `GET /api/v1/executions/{execution_id}/recovery` — Get Recovery Actions

**Auth:** VIEWER, ENGINEER, ADMIN

**Response `200`:**
```json
{
  "execution_id": "uuid",
  "recovery_actions": [
    {
      "action_id": "uuid",
      "strategy_type": "exponential_backoff",
      "status": "COMPLETED | PENDING | FAILED | AWAITING_APPROVAL | ROLLED_BACK",
      "preconditions": { "retry_count": 0, "tool_idempotent": true },
      "outcome": "SUCCESS | FAILURE | PARTIAL",
      "risk_level": "LOW",
      "approval_required": false,
      "approved_by": "null | user_id",
      "started_at": "ISO8601",
      "completed_at": "ISO8601",
      "tokens_used": 0
    }
  ],
  "total_recovery_attempts": 1,
  "recovery_budget_used_tokens": 0,
  "recovery_budget_total_tokens": 10000
}
```

**Error Codes:** `EXECUTION_NOT_FOUND` (404)

---

#### `POST /api/v1/recovery/actions/{action_id}/approve` — Approve Recovery Action

**Auth:** ENGINEER, ADMIN

**Request Body:**
```json
{
  "decision": "APPROVE | REJECT | APPROVE_WITH_MODIFICATION",
  "reason": "Reviewed RCA; replanning is appropriate given detected loop",
  "modification": null
}
```

**Response `200`:**
```json
{
  "action_id": "uuid",
  "decision": "APPROVE",
  "approved_by": "user_id",
  "approved_at": "ISO8601",
  "execution_will_resume": true
}
```

**Error Codes:** `ACTION_NOT_FOUND` (404), `ACTION_NOT_AWAITING_APPROVAL` (409), `APPROVAL_ALREADY_DECIDED` (409)

---

#### `GET /api/v1/agents/{agent_id}/recovery/history` — Get Recovery History

**Auth:** VIEWER, ENGINEER, ADMIN

**Query Params:** `start_date`, `end_date`, `strategy_type`, `outcome`, `page`, `page_size`

**Response `200`:**
```json
{
  "agent_id": "uuid",
  "recovery_actions": [
    {
      "action_id": "uuid",
      "execution_id": "uuid",
      "strategy_type": "exponential_backoff",
      "outcome": "SUCCESS",
      "started_at": "ISO8601"
    }
  ],
  "total": 34,
  "page": 1,
  "page_size": 20
}
```

---

### 4.7 Analytics

#### `GET /api/v1/analytics/dashboard` — Get Dashboard Summary Stats

**Auth:** VIEWER, ENGINEER, ADMIN

**Query Params:** `time_range` (1h, 24h, 7d, 30d; default 24h)

**Response `200`:**
```json
{
  "time_range": "24h",
  "evaluated_at": "ISO8601",
  "totals": {
    "executions": 142,
    "executions_completed": 128,
    "executions_failed": 11,
    "executions_running": 3,
    "success_rate": 0.901,
    "recovery_actions_triggered": 18,
    "recovery_success_rate": 0.833
  },
  "failure_breakdown": {
    "tool_timeout": 4,
    "rate_limit_exceeded": 3,
    "context_overflow": 2,
    "malformed_output": 1,
    "other": 1
  },
  "avg_execution_duration_ms": 34200,
  "avg_tokens_per_execution": 6840,
  "top_failing_agents": [
    { "agent_id": "uuid", "name": "web-researcher", "failure_count": 4 }
  ]
}
```

---

#### `GET /api/v1/analytics/agents/{agent_id}/health-metrics` — Get Agent Health Metrics

**Auth:** VIEWER, ENGINEER, ADMIN

**Query Params:** `time_range`, `granularity` (1h, 6h, 1d)

**Response `200`:**
```json
{
  "agent_id": "uuid",
  "time_range": "7d",
  "granularity": "1d",
  "series": [
    {
      "timestamp": "ISO8601",
      "success_rate": 0.95,
      "failure_rate": 0.05,
      "avg_latency_ms": 2100,
      "p99_latency_ms": 8900,
      "executions_count": 20,
      "avg_tokens_used": 5200
    }
  ]
}
```

---

#### `GET /api/v1/analytics/models/performance` — Get Model Performance Metrics

**Auth:** ENGINEER, ADMIN

**Query Params:** `model_type` (failure_prediction, rca, anomaly_detection), `time_range`

**Response `200`:**
```json
{
  "model_type": "failure_prediction",
  "time_range": "30d",
  "current_model_version": "xgboost-v1.3.2",
  "metrics": {
    "accuracy": 0.891,
    "precision": 0.874,
    "recall": 0.909,
    "f1_score": 0.891,
    "auc_roc": 0.943,
    "false_positive_rate": 0.08,
    "false_negative_rate": 0.09
  },
  "prediction_volume": 2140,
  "correct_predictions": 1906,
  "last_evaluated_at": "ISO8601"
}
```

---

### 4.8 Model Management

#### `GET /api/v1/models` — Get Active Models

**Auth:** VIEWER, ENGINEER, ADMIN

**Response `200`:**
```json
{
  "models": [
    {
      "model_id": "uuid",
      "model_type": "failure_prediction | rca | anomaly_detection",
      "version": "1.3.2",
      "artifact_path": "models/failure_prediction/v1.3.2/model.joblib",
      "is_active": true,
      "metrics": {
        "accuracy": 0.891,
        "auc_roc": 0.943
      },
      "trained_at": "ISO8601"
    }
  ]
}
```

---

#### `POST /api/v1/models/upload` — Upload Model

**Auth:** ADMIN

**Request:** `multipart/form-data`

| Field | Type | Description |
|---|---|---|
| `model_type` | string | `failure_prediction \| rca \| anomaly_detection` |
| `version` | string | Semantic version string |
| `artifact` | file | Model artifact (`.joblib`, `.pt`, `.onnx`) |
| `metrics` | JSON string | Evaluation metrics |
| `activate` | boolean | Whether to set as active model immediately |

**Response `201`:**
```json
{
  "model_id": "uuid",
  "model_type": "failure_prediction",
  "version": "1.4.0",
  "artifact_path": "models/failure_prediction/v1.4.0/model.joblib",
  "is_active": false,
  "uploaded_by": "user_id",
  "uploaded_at": "ISO8601"
}
```

**Error Codes:** `INVALID_MODEL_TYPE` (422), `VERSION_ALREADY_EXISTS` (409), `INVALID_ARTIFACT` (422)

---

#### `GET /api/v1/models/{model_type}/versions` — Get Model Versions

**Auth:** VIEWER, ENGINEER, ADMIN

**Response `200`:**
```json
{
  "model_type": "failure_prediction",
  "versions": [
    {
      "model_id": "uuid",
      "version": "1.3.2",
      "is_active": true,
      "metrics": {},
      "trained_at": "ISO8601"
    },
    {
      "model_id": "uuid",
      "version": "1.3.1",
      "is_active": false,
      "metrics": {},
      "trained_at": "ISO8601"
    }
  ]
}
```

---

### 4.9 Admin

#### `GET /api/v1/admin/audit-log` — Get Audit Log

**Auth:** ADMIN

**Query Params:** `entity_type`, `entity_id`, `action`, `actor`, `start_date`, `end_date`, `page`, `page_size` (max 200)

**Response `200`:**
```json
{
  "entries": [
    {
      "log_id": "uuid",
      "entity_type": "recovery_action | agent | execution | model | user",
      "entity_id": "uuid",
      "action": "CREATED | UPDATED | DELETED | APPROVED | REJECTED | TIMED_OUT | LOGIN | ...",
      "actor": "user_id | system",
      "details": {},
      "created_at": "ISO8601"
    }
  ],
  "total": 5420,
  "page": 1,
  "page_size": 50
}
```

---

#### `POST /api/v1/admin/users` — Create User

**Auth:** ADMIN

**Request Body:**
```json
{
  "email": "engineer@company.com",
  "name": "Jane Smith",
  "role": "ENGINEER",
  "password": "temporary-password-hash",
  "send_invite_email": true
}
```

**Response `201`:**
```json
{
  "user_id": "uuid",
  "email": "engineer@company.com",
  "name": "Jane Smith",
  "role": "ENGINEER",
  "created_at": "ISO8601",
  "invite_sent": true
}
```

**Error Codes:** `EMAIL_ALREADY_EXISTS` (409), `INVALID_ROLE` (422)

---

#### `GET /api/v1/admin/health` — Get System Health

**Auth:** ADMIN, ENGINEER

**Response `200`:**
```json
{
  "status": "HEALTHY | DEGRADED | UNHEALTHY",
  "evaluated_at": "ISO8601",
  "components": {
    "database": { "status": "HEALTHY", "latency_ms": 3 },
    "redis": { "status": "HEALTHY", "latency_ms": 1 },
    "prediction_service": { "status": "HEALTHY", "model_version": "xgboost-v1.3.2" },
    "rca_service": { "status": "HEALTHY" },
    "recovery_engine": { "status": "HEALTHY" },
    "telemetry_collector": { "status": "HEALTHY", "events_per_second": 142 },
    "ollama": { "status": "HEALTHY", "loaded_models": ["qwen2.5:1.5b-instruct-q4_K_M"], "gpu_offloaded": true, "context_length": 2048 }
  },
  "active_executions": 7,
  "queued_executions": 2,
  "uptime_seconds": 86400
}
```

---

## 5. WebSocket Endpoint

### Endpoint

```
ws://host/ws/executions/{execution_id}/stream
```

### Authentication

Pass JWT token or API key as query parameter on connection:

```
ws://host/ws/executions/{id}/stream?token=<jwt>
ws://host/ws/executions/{id}/stream?api_key=<key>
```

### Connection Lifecycle

1. Client connects → server sends `CONNECTED` event with current execution state.
2. Server streams events as they occur (telemetry, step completions, predictions, recovery actions).
3. Client may send `PING` frames; server responds with `PONG`.
4. On execution terminal state (`COMPLETED`, `FAILED`, `CANCELLED`), server sends a `STREAM_ENDED` event and closes the connection with code 1000.
5. On authentication failure, server closes with code 4001.

### Event Types

| Event Type | Trigger | Description |
|---|---|---|
| `CONNECTED` | On WebSocket handshake | Current execution state snapshot |
| `STEP_STARTED` | Execution step begins | Step metadata |
| `STEP_COMPLETED` | Execution step ends | Step result + latency |
| `TOOL_CALL_STARTED` | Tool invocation begins | Tool name, arguments |
| `TOOL_CALL_COMPLETED` | Tool invocation ends | Tool result, success flag |
| `LLM_CALL_STARTED` | LLM prompt sent | Token count estimate |
| `LLM_CALL_COMPLETED` | LLM response received | Output, token count |
| `FAILURE_DETECTED` | Failure event raised | Failure type, severity |
| `PREDICTION_UPDATED` | Failure probability recalculated | New probability, risk category |
| `RCA_COMPLETED` | RCA report ready | Report summary |
| `RECOVERY_STARTED` | Recovery strategy begins | Strategy type |
| `RECOVERY_COMPLETED` | Recovery strategy ends | Outcome |
| `APPROVAL_REQUIRED` | Human approval needed | Approval request details |
| `EXECUTION_COMPLETED` | Execution reaches terminal state | Final outcome |
| `STREAM_ENDED` | Stream closing | Reason |

### Message Schema

```json
{
  "$schema": "http://json-schema.org/draft-07/schema#",
  "type": "object",
  "required": ["event_type", "execution_id", "timestamp", "data"],
  "properties": {
    "event_type": {
      "type": "string",
      "enum": ["CONNECTED", "STEP_STARTED", "STEP_COMPLETED", "TOOL_CALL_STARTED",
               "TOOL_CALL_COMPLETED", "LLM_CALL_STARTED", "LLM_CALL_COMPLETED",
               "FAILURE_DETECTED", "PREDICTION_UPDATED", "RCA_COMPLETED",
               "RECOVERY_STARTED", "RECOVERY_COMPLETED", "APPROVAL_REQUIRED",
               "EXECUTION_COMPLETED", "STREAM_ENDED"]
    },
    "execution_id": { "type": "string", "format": "uuid" },
    "sequence_number": { "type": "integer" },
    "timestamp": { "type": "string", "format": "date-time" },
    "data": {
      "type": "object",
      "description": "Event-specific payload; schema varies by event_type"
    }
  }
}
```

**Example `FAILURE_DETECTED` message:**
```json
{
  "event_type": "FAILURE_DETECTED",
  "execution_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
  "sequence_number": 47,
  "timestamp": "2024-01-15T10:35:22Z",
  "data": {
    "failure_type": "tool_timeout",
    "severity": "HIGH",
    "tool_name": "search_web",
    "latency_ms": 31500,
    "recovery_will_be_attempted": true,
    "predicted_strategy": "exponential_backoff"
  }
}
```

**Example `APPROVAL_REQUIRED` message:**
```json
{
  "event_type": "APPROVAL_REQUIRED",
  "execution_id": "uuid",
  "sequence_number": 83,
  "timestamp": "ISO8601",
  "data": {
    "action_id": "uuid",
    "strategy": "task_replanning",
    "risk_level": "HIGH",
    "expires_at": "ISO8601",
    "approval_url": "https://dashboard/recovery/actions/{action_id}/approve"
  }
}
```

---

## 6. Internal Service Communication

### Design Principles

- **Synchronous REST** is used for user-facing request/response flows where immediate acknowledgement is needed (< 500 ms SLA).
- **Asynchronous Redis Pub/Sub** is used for telemetry pipelines, background processing, and cross-service notifications where eventual consistency is acceptable.
- **Redis Streams** (not pub/sub) are used for durable telemetry event queues where events must not be lost (consumer groups, acknowledgement).

### Service Communication Table

| Caller → Receiver | Mechanism | Topic / Endpoint | Payload Summary | Latency SLA |
|---|---|---|---|---|
| API Gateway → Agent Execution Service | Sync REST | `POST /internal/executions` | Execution start request | < 200 ms |
| API Gateway → Recovery Engine | Sync REST | `GET /internal/recovery/{execution_id}` | Approval decision | < 100 ms |
| Agent Execution Service → Telemetry Collector | Async Redis Stream | `stream:telemetry:events` | Telemetry event JSON | < 50 ms (enqueue) |
| Telemetry Collector → Observability Service | Async Redis Pub/Sub | `channel:anomaly:detected` | Anomaly alert payload | < 100 ms |
| Observability Service → Failure Prediction Service | Async Redis Pub/Sub | `channel:prediction:request` | Feature vector for prediction | < 200 ms |
| Failure Prediction Service → Recovery Engine | Async Redis Pub/Sub | `channel:failure:detected` | Prediction result + execution context | < 100 ms |
| Recovery Engine → RCA Service | Sync REST | `POST /internal/rca/analyse` | Evidence bundle | < 10 000 ms (RCA timeout) |
| Recovery Engine → Agent Execution Service | Sync REST | `POST /internal/executions/{id}/resume` | Recovery decision + checkpoint | < 500 ms |
| Recovery Engine → Notification Service | Async Redis Pub/Sub | `channel:approval:required` | Approval request JSON | < 200 ms |
| Model Management Service → Failure Prediction Service | Async Redis Pub/Sub | `channel:model:updated` | New model version metadata | < 500 ms |
| Any Service → Audit Log Writer | Async Redis Stream | `stream:audit:events` | Audit log entry JSON | < 50 ms (enqueue) |
| WebSocket Gateway → Agent Execution Service | Sync REST (SSE bridge) | `GET /internal/executions/{id}/events` | Server-sent events stream | < 50 ms per event |

### Internal Authentication

Internal service calls use a shared service token (`X-Service-Token` header) validated against an environment variable. Service tokens are rotated on deployment. They are **not** accessible via the public API.

---

## 7. Error Response Standard

### Error Response Shape

All API errors return a consistent JSON envelope:

```json
{
  "error": {
    "code": "EXECUTION_NOT_FOUND",
    "message": "No execution with ID '3fa85f64-5717-4562-b3fc-2c963f66afa6' was found.",
    "details": {
      "execution_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6"
    },
    "request_id": "req_01ARZ3NDEKTSV4RRFFQ69G5FAV",
    "documentation_url": "https://docs.agentic-platform.internal/errors/EXECUTION_NOT_FOUND"
  }
}
```

### Complete Error Code Registry

| HTTP Status | Error Code | Description |
|---|---|---|
| 400 | `INVALID_REQUEST` | Malformed request body or query parameters |
| 400 | `INVALID_CURSOR` | Pagination cursor is malformed or expired |
| 400 | `INVALID_DATE_RANGE` | `start_date` is after `end_date` |
| 401 | `UNAUTHORIZED` | Missing or invalid authentication credentials |
| 401 | `TOKEN_EXPIRED` | JWT token has expired |
| 401 | `INVALID_API_KEY` | API key is invalid or revoked |
| 403 | `FORBIDDEN` | Authenticated but insufficient role for this action |
| 403 | `AGENT_SCOPE_VIOLATION` | Agent client attempted to access another agent's data |
| 404 | `AGENT_NOT_FOUND` | No agent with the given ID exists |
| 404 | `EXECUTION_NOT_FOUND` | No execution with the given ID exists |
| 404 | `PREDICTION_NOT_AVAILABLE` | No prediction computed for this execution yet |
| 404 | `RCA_NOT_AVAILABLE` | No RCA report exists for this execution |
| 404 | `ACTION_NOT_FOUND` | No recovery action with the given ID exists |
| 404 | `MODEL_NOT_FOUND` | No model with the given type/version exists |
| 404 | `USER_NOT_FOUND` | No user with the given ID exists |
| 409 | `AGENT_NAME_CONFLICT` | An agent with this name already exists |
| 409 | `IDEMPOTENCY_CONFLICT` | Request with this idempotency key already processed |
| 409 | `EXECUTION_ALREADY_TERMINAL` | Cannot cancel/modify a completed or failed execution |
| 409 | `RCA_ALREADY_RUNNING` | An RCA is already in progress for this execution |
| 409 | `RETRAIN_ALREADY_RUNNING` | A model retrain job is already running |
| 409 | `APPROVAL_ALREADY_DECIDED` | Recovery action has already been approved or rejected |
| 409 | `ACTION_NOT_AWAITING_APPROVAL` | Recovery action is not in AWAITING_APPROVAL state |
| 409 | `VERSION_ALREADY_EXISTS` | A model with this version string already exists |
| 409 | `AGENT_HAS_ACTIVE_EXECUTIONS` | Cannot delete agent with running executions |
| 409 | `EMAIL_ALREADY_EXISTS` | A user with this email already exists |
| 422 | `INVALID_CONFIG` | Agent configuration fails schema validation |
| 422 | `TOOL_NOT_REGISTERED` | Specified tool is not registered in the platform |
| 422 | `INVALID_EVENT_TYPE` | Telemetry event type is not in the allowed enum |
| 422 | `INVALID_PAYLOAD` | Telemetry event payload fails schema validation |
| 422 | `INVALID_INPUT` | Execution input data fails declared schema |
| 422 | `INVALID_MODEL_TYPE` | Unknown model type specified |
| 422 | `INVALID_ARTIFACT` | Uploaded model artifact failed integrity check |
| 422 | `INSUFFICIENT_TRAINING_DATA` | Not enough data to retrain the model |
| 422 | `INVALID_ROLE` | Unknown role specified |
| 429 | `RATE_LIMIT_EXCEEDED` | Request rate limit reached; see `Retry-After` header |
| 503 | `AGENT_UNAVAILABLE` | Target agent is in an error state and cannot accept executions |
| 503 | `SERVICE_UNAVAILABLE` | Downstream service is temporarily unavailable |
| 503 | `PREDICTION_SERVICE_UNAVAILABLE` | ML model service is not reachable |
| 504 | `UPSTREAM_TIMEOUT` | Internal upstream service timed out |
| 500 | `INTERNAL_ERROR` | Unexpected server error; `request_id` included for tracing |

### Validation Error Detail Format

For `422 INVALID_CONFIG` and similar schema validation errors, `details` contains the validation errors:

```json
{
  "error": {
    "code": "INVALID_CONFIG",
    "message": "Agent configuration is invalid",
    "details": {
      "validation_errors": [
        {
          "field": "config.tool_timeout_ms",
          "message": "Value must be between 1000 and 300000",
          "received": 500
        }
      ]
    },
    "request_id": "..."
  }
}
```

---

## 8. Rate Limiting Strategy

### Algorithm

**Token Bucket** algorithm implemented in Redis. Each client (identified by `user_id` for JWT, `api_key` for AGENT) has a bucket per endpoint group. Limits are enforced at the API Gateway layer before reaching service handlers.

### Rate Limits by Role and Endpoint Group

| Endpoint Group | ADMIN | ENGINEER | VIEWER | AGENT |
|---|---|---|---|---|
| Agent CRUD | 100 req/min | 60 req/min | 30 req/min | 10 req/min |
| Execution Management | 200 req/min | 100 req/min | 50 req/min | 300 req/min |
| Telemetry Ingest (`POST /telemetry`) | — | 500 req/min | — | 2000 req/min |
| Failure Prediction (read) | 200 req/min | 100 req/min | 60 req/min | 100 req/min |
| RCA | 100 req/min | 50 req/min | 30 req/min | 20 req/min |
| Recovery Approval | 100 req/min | 50 req/min | — | — |
| Analytics (read) | 100 req/min | 60 req/min | 30 req/min | — |
| Model Management | 50 req/min | 20 req/min | 10 req/min | — |
| Admin | 200 req/min | — | — | — |
| **Global per-client burst** | 500 req/min | 300 req/min | 100 req/min | 500 req/min |

### Rate Limit Response Headers

All responses include current rate limit state:

```
X-RateLimit-Limit: 100
X-RateLimit-Remaining: 73
X-RateLimit-Reset: 1700001660
Retry-After: 12   (only on 429 responses)
```

### Batch Endpoints

`POST /api/v1/telemetry/events/batch` counts as **1 request** against the rate limit but the batch size is capped at 100 events per call, with a payload size limit of 1 MB.

---

## 9. Pagination Standard

### Offset Pagination (Lists)

Used for: agents list, executions list, recovery history, audit log, model versions.

**Request query params:**
```
?page=1&page_size=20
```
- `page`: 1-indexed. Default: 1.
- `page_size`: Items per page. Default: 20. Max: 100 (200 for audit log with ADMIN role).

**Response envelope:**
```json
{
  "items": [],
  "total": 150,
  "page": 1,
  "page_size": 20,
  "total_pages": 8
}
```

### Cursor-Based Pagination (Telemetry, High-Volume Streams)

Used for: `GET /executions/{id}/trace`, high-volume event queries.

Cursor-based pagination is used because telemetry streams are append-only and high-volume; offset pagination on large tables has O(n) cost on the DB.

**Request query params:**
```
?cursor=<opaque_cursor>&limit=200
```
- `cursor`: Opaque base64-encoded string encoding `(last_event_id, last_created_at)`. Absent on first request.
- `limit`: Items per page. Default: 100. Max: 500.

**Response envelope:**
```json
{
  "events": [],
  "next_cursor": "eyJsYXN0X2V2ZW50X2lkIjoiYWJjZCJ9",
  "has_more": true,
  "count": 200
}
```

**Cursor expiry:** Cursors are valid for **24 hours**. Expired cursors return `400 INVALID_CURSOR`.

**Sort order:** Telemetry is always returned oldest-first (`ORDER BY created_at ASC`) within a cursor page. This is non-configurable for consistency.

---

## 10. OpenAPI/Swagger Generation Plan

### Toolchain

- **FastAPI** with **Pydantic v2** generates the OpenAPI 3.1 schema automatically from route decorators and Pydantic models.
- Schema is served at `/openapi.json` and `/openapi.yaml`.
- **Swagger UI** is served at `/docs` (development and staging only; disabled in production by default, controlled via `ENABLE_SWAGGER_UI` env var).
- **ReDoc** is served at `/redoc` (all environments).

### Pydantic Model Conventions

```python
from pydantic import BaseModel, Field
from typing import Literal
import uuid
from datetime import datetime

class AgentConfig(BaseModel):
    model_config = {"json_schema_extra": {"example": {...}}}

    model: str = Field(..., description="LLM model identifier (e.g. 'qwen2.5:1.5b-instruct-q4_K_M')")
    tool_timeout_ms: int = Field(30000, ge=1000, le=300000,
                                  description="Per-tool call timeout in milliseconds")
    max_steps: int = Field(50, ge=1, le=500)
    checkpoint_interval_steps: int = Field(5, ge=1)
    recovery_budget_tokens: int = Field(10000, ge=500)
```

### Schema Customisation

- All response models inherit from a `BaseResponse` class that adds `request_id` to every response.
- Error responses use a dedicated `ErrorResponse` Pydantic model, registered as the default response for all 4xx/5xx status codes.
- OpenAPI `tags` are used to group endpoints by domain (Agents, Executions, Telemetry, etc.).
- `operationId` is set explicitly on each route to ensure stable client SDK generation.

### Client SDK Generation

- **Python SDK:** Generated from OpenAPI schema using `openapi-python-client`. Published to internal PyPI.
- **TypeScript SDK:** Generated using `openapi-typescript-codegen`. Published to internal npm registry. Used by the React frontend.
- SDK generation runs as a **GitHub Actions step** on every merge to `main` that modifies a route or Pydantic model.

### Schema Validation CI Step

```yaml
# .github/workflows/api-schema.yml
- name: Generate OpenAPI schema
  run: python -c "import app; import json; print(json.dumps(app.openapi()))" > openapi.json

- name: Validate schema
  run: npx @redocly/cli lint openapi.json

- name: Check for breaking changes
  run: npx openapi-diff openapi-previous.json openapi.json --fail-on-incompatible
```

### Documentation Enrichment

Each endpoint includes:
- `summary`: One-line description
- `description`: Multi-line markdown with usage notes and links to related endpoints
- `response` examples: At least one success example and one error example per endpoint
- `deprecated: true` flag for sunset endpoints

---

*End of API_DESIGN.md*
