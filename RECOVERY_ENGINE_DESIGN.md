# Recovery Engine Design
## Agentic AI Failure Prediction & Self-Healing Platform

> **Document Type:** Engineering Design Specification  
> **Version:** 1.0.0  
> **Status:** Draft  
> **Authors:** Reliability Engineering & AI Safety Architecture Team

---

## Table of Contents

1. [Failure Taxonomy](#1-failure-taxonomy)
2. [Root Cause Analysis Workflow](#2-root-cause-analysis-workflow)
3. [Recovery Strategy Catalogue](#3-recovery-strategy-catalogue)
4. [Recovery Decision Logic](#4-recovery-decision-logic)
5. [Retry and Rollback Strategy](#5-retry-and-rollback-strategy)
6. [Recovery Verification](#6-recovery-verification)
7. [Safety Controls](#7-safety-controls)
8. [Human Approval Workflow](#8-human-approval-workflow)

---

## 1. Failure Taxonomy

Failures are classified into five top-level categories. Each failure type has a defined trigger condition, severity rating (CRITICAL / HIGH / MEDIUM / LOW), and auto-recoverability flag. Severity determines the urgency of response; auto-recoverability determines whether human approval is required.

| Category | Failure Type | Trigger Condition | Severity | Auto-recoverable? |
|---|---|---|---|---|
| **Tool Failures** | `tool_timeout` | Tool call wall-clock time exceeds configured `tool_timeout_ms` threshold (default 30 000 ms) | HIGH | ✅ Yes |
| **Tool Failures** | `invalid_tool_args` | Tool invocation schema validation fails (Pydantic `ValidationError` or JSON Schema mismatch); argument types or required fields missing | MEDIUM | ✅ Yes |
| **Tool Failures** | `auth_failure` | Tool call returns HTTP 401/403, or OAuth token refresh fails after one retry; credential store lookup returns no valid secret | HIGH | ❌ No (requires secret rotation) |
| **Resource Failures** | `rate_limit_exceeded` | Tool/API returns HTTP 429 or vendor-specific rate-limit error; `Retry-After` header present | MEDIUM | ✅ Yes |
| **LLM Failures** | `context_overflow` | Token count of assembled prompt exceeds model's context window (default: 2048 tokens for `qwen2.5:1.5b-instruct-q4_K_M` via Ollama; hard cap enforced by `OLLAMA_CONTEXT_LENGTH` env var); tokenizer reports overflow before call | HIGH | ✅ Yes |
| **Logic Failures** | `repeated_tool_calls` | Identical `(tool_name, arguments_hash)` pair observed ≥ 3 times within a single execution; execution fingerprint matches prior state | HIGH | ✅ Yes |
| **LLM Failures** | `malformed_output` | LLM response fails structured output parsing (JSON decode error, missing required keys, type mismatch in response schema) for ≥ 2 consecutive steps | MEDIUM | ✅ Yes |
| **Execution Failures** | `dependency_failure` | An upstream service or sub-agent that the current execution depends on returns a non-transient error (HTTP 5xx, service unavailable) or times out beyond its SLA | HIGH | ✅ Partial |
| **Execution Failures** | `excessive_retries` | The same operation (tool call or LLM call) has been retried ≥ `max_op_retries` (default 5) times without success | CRITICAL | ❌ No |
| **Resource Failures** | `latency_anomaly` | Rolling p99 latency for the last 10 steps exceeds 3× the agent's historical baseline p50; detected by the Observability Service | MEDIUM | ✅ Yes |
| **Execution Failures** | `unexpected_termination` | Agent process exits with non-zero code, or no heartbeat received within `heartbeat_timeout_ms` (default 60 000 ms), or execution record not updated for > 2× expected step duration | CRITICAL | ❌ No (requires investigation) |

### Severity Definitions

| Severity | Description | Max Auto-Recovery Time | Escalation |
|---|---|---|---|
| CRITICAL | Execution cannot continue; data integrity at risk | Immediate | Page SRE on-call |
| HIGH | Execution is blocked; objective cannot be met without intervention | < 60 s | Alert engineer |
| MEDIUM | Degraded performance or partial failure; execution may self-correct | < 300 s | Log + dashboard |
| LOW | Minor anomaly; execution proceeds normally | < 600 s | Log only |

---

## 2. Root Cause Analysis Workflow

The RCA pipeline runs synchronously when a failure event is detected and must complete within **10 seconds** (configurable via `rca_timeout_ms`). It proceeds through five ordered stages.

### 2.1 Evidence Collection

The RCA engine queries the following telemetry fields from the `telemetry_events`, `tool_calls`, and `execution_steps` tables for the **last 50 events** of the failing execution:

| Telemetry Field | Source Table | Purpose |
|---|---|---|
| `event_type` | `telemetry_events` | Categorise event stream |
| `payload.error_code` | `telemetry_events` | Map to known error taxonomy |
| `payload.tool_name` | `telemetry_events` | Identify offending tool |
| `payload.latency_ms` | `telemetry_events` | Detect latency anomalies |
| `payload.token_count` | `telemetry_events` | Detect context overflow |
| `payload.retry_count` | `telemetry_events` | Identify retry exhaustion |
| `tool_calls.success` | `tool_calls` | Surface failed tool calls |
| `tool_calls.error_message` | `tool_calls` | Exact error string |
| `tool_calls.tool_name` | `tool_calls` | Tool identity |
| `tool_calls.arguments` | `tool_calls` | Argument patterns (hashed for loop detection) |
| `execution_steps.latency_ms` | `execution_steps` | Per-step timing |
| `execution_steps.step_type` | `execution_steps` | LLM vs tool step classification |
| `executions.status` | `executions` | Overall execution state |
| `executions.error_message` | `executions` | Top-level error |

Evidence is serialised into an `EvidenceBundle`:

```json
{
  "execution_id": "uuid",
  "evidence_window_events": 50,
  "tool_call_failures": [
    {
      "tool_call_id": "uuid",
      "tool_name": "string",
      "error_message": "string",
      "latency_ms": 31500,
      "called_at": "ISO8601"
    }
  ],
  "step_latencies_ms": [120, 145, 29800],
  "token_counts": [1024, 2048, 32100],
  "retry_counts": {"search_web": 3, "execute_code": 5},
  "tool_call_hashes": ["sha256_of_name+args"],
  "last_error_code": "TIMEOUT",
  "execution_duration_ms": 94000
}
```

### 2.2 Deterministic Rule Matching

Rules are evaluated in priority order (lower number = higher priority). The first matching rule terminates the rule chain and sets `rule_confidence`. All rules are evaluated against the `EvidenceBundle`.

| Priority | Rule ID | Trigger Condition | Conclusion | `rule_confidence` |
|---|---|---|---|---|
| 1 | `RULE_LOOP_DETECTED` | `len(set(tool_call_hashes)) < len(tool_call_hashes)` AND duplicate count ≥ 3 | `failure_type = repeated_tool_calls` | 0.98 |
| 2 | `RULE_EXCESSIVE_RETRIES` | Any `retry_counts[tool] >= max_op_retries` | `failure_type = excessive_retries` | 0.97 |
| 3 | `RULE_CONTEXT_OVERFLOW` | Any `token_counts[i] >= model_context_limit * 0.95` | `failure_type = context_overflow` | 0.99 |
| 4 | `RULE_TOOL_TIMEOUT` | Any `tool_call.latency_ms > tool_timeout_ms` AND `tool_call.success = false` | `failure_type = tool_timeout` | 0.96 |
| 5 | `RULE_AUTH_FAILURE` | `last_error_code IN ["401", "403", "INVALID_CREDENTIALS", "TOKEN_EXPIRED"]` | `failure_type = auth_failure` | 0.98 |
| 6 | `RULE_RATE_LIMIT` | `last_error_code IN ["429", "RATE_LIMIT", "QUOTA_EXCEEDED"]` | `failure_type = rate_limit_exceeded` | 0.97 |
| 7 | `RULE_MALFORMED_OUTPUT` | ≥ 2 consecutive steps with `step_type = "llm"` AND `output` fails schema validation | `failure_type = malformed_output` | 0.93 |
| 8 | `RULE_INVALID_ARGS` | `last_error_code IN ["VALIDATION_ERROR", "SCHEMA_MISMATCH"]` AND `tool_calls.success = false` | `failure_type = invalid_tool_args` | 0.95 |
| 9 | `RULE_DEPENDENCY_FAILURE` | External service 5xx in `tool_calls.error_message` AND `tool_name` is a known external integration | `failure_type = dependency_failure` | 0.90 |
| 10 | `RULE_LATENCY_ANOMALY` | Rolling p99 of `step_latencies_ms` > 3× historical p50 (fetched from `model_versions.metrics`) | `failure_type = latency_anomaly` | 0.85 |
| 11 | `RULE_UNEXPECTED_TERM` | `executions.status = "TERMINATED"` AND no matching rule above | `failure_type = unexpected_termination` | 0.75 |
| 12 | `RULE_UNKNOWN` | No prior rule matched | `failure_type = "unknown"` | 0.10 |

### 2.3 LLM-Assisted Reasoning

LLM reasoning is invoked **only when** at least one of these conditions is true:

- `rule_confidence < 0.80` (deterministic rules are uncertain)
- `failure_type = "unknown"`
- `failure_type = "unexpected_termination"` (always warrants deeper analysis)
- Operator configuration flag `always_llm_rca = true`

**Prompt Structure:**

```
System: You are an AI reliability engineer performing root cause analysis.
You MUST ground every claim in the telemetry data provided. Do NOT invent
causes not evidenced in the data. Your response MUST reference specific
field names and values from the EvidenceBundle.

User:
## Failing Execution Context
- execution_id: {execution_id}
- agent_type: {agent_type}
- failure_type (rule-detected): {failure_type}
- rule_confidence: {rule_confidence}

## EvidenceBundle (JSON)
{evidence_bundle_json}

## Task
1. Identify the root cause, citing specific evidence fields (e.g., "tool_calls[2].latency_ms=31500 exceeds threshold").
2. Assess whether the rule-detected failure_type is correct. If not, propose a correction with evidence.
3. Suggest the most appropriate recovery strategy from: [exponential_backoff, controlled_retry,
   alternative_tool_selection, model_fallback, prompt_adjustment, context_compression,
   checkpoint_restoration, task_replanning, execution_rollback].
4. Assign a confidence score (0.0–1.0) for your analysis.

## Output Format (strict JSON)
{
  "root_cause_description": "...",
  "evidence_citations": ["field_name=value", ...],
  "failure_type_confirmed": true|false,
  "corrected_failure_type": "...|null",
  "recommended_strategy": "...",
  "llm_confidence": 0.0-1.0
}
```

**Hallucination Prevention (Grounding Rules):**

1. The LLM response is parsed with strict JSON schema validation; any response without `evidence_citations` is rejected.
2. Each entry in `evidence_citations` must match a field path present in the `EvidenceBundle`; unmatched citations are stripped and `llm_confidence` is penalised by 0.1 per unmatched citation.
3. Temperature is set to **0.1** for all RCA calls to minimise creative fabrication.
4. If `evidence_citations` list is empty after validation, `llm_confidence` is clamped to 0.0 and the LLM result is discarded.
5. The LLM is never shown prior RCA reports for the same execution (prevents confirmation bias).

### 2.4 Confidence Scoring

Final confidence is computed by combining rule-based and LLM-based scores:

```python
def compute_final_confidence(
    rule_confidence: float,
    llm_confidence: float | None,
    llm_invoked: bool,
    citation_penalty: float
) -> float:
    if not llm_invoked:
        return rule_confidence

    # Penalise LLM confidence for ungrounded citations
    adjusted_llm = max(0.0, llm_confidence - citation_penalty)

    # Weighted combination: rules are more trustworthy than LLM for structured errors
    if rule_confidence >= 0.80:
        # Rule is confident — LLM is a secondary signal
        final = 0.70 * rule_confidence + 0.30 * adjusted_llm
    else:
        # Rule is uncertain — LLM carries more weight
        final = 0.40 * rule_confidence + 0.60 * adjusted_llm

    return round(min(1.0, max(0.0, final)), 4)
```

**Confidence Thresholds and Actions:**

| Confidence Range | Interpretation | Action |
|---|---|---|
| 0.90 – 1.00 | High confidence | Proceed with auto-recovery |
| 0.70 – 0.89 | Moderate confidence | Proceed with auto-recovery, log uncertainty |
| 0.50 – 0.69 | Low confidence | Attempt recovery, flag for engineer review |
| 0.00 – 0.49 | Insufficient evidence | Do not auto-recover; escalate to human |

### 2.5 RCA Output Schema

```json
{
  "$schema": "http://json-schema.org/draft-07/schema#",
  "type": "object",
  "required": ["failure_type", "root_cause_description", "evidence_list", "confidence", "recommended_action"],
  "properties": {
    "report_id": { "type": "string", "format": "uuid" },
    "execution_id": { "type": "string", "format": "uuid" },
    "failure_type": {
      "type": "string",
      "enum": ["tool_timeout", "invalid_tool_args", "auth_failure", "rate_limit_exceeded",
               "context_overflow", "repeated_tool_calls", "malformed_output",
               "dependency_failure", "excessive_retries", "latency_anomaly",
               "unexpected_termination", "unknown"]
    },
    "root_cause_description": { "type": "string", "minLength": 10 },
    "evidence_list": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["field", "value", "significance"],
        "properties": {
          "field": { "type": "string" },
          "value": {},
          "significance": { "type": "string" }
        }
      }
    },
    "confidence": { "type": "number", "minimum": 0.0, "maximum": 1.0 },
    "recommended_action": {
      "type": "string",
      "enum": ["exponential_backoff", "controlled_retry", "alternative_tool_selection",
               "model_fallback", "prompt_adjustment", "context_compression",
               "checkpoint_restoration", "task_replanning", "execution_rollback",
               "escalate_to_human", "no_action"]
    },
    "rule_matched": { "type": "string" },
    "llm_assisted": { "type": "boolean" },
    "llm_confidence": { "type": ["number", "null"] },
    "diagnosed_at": { "type": "string", "format": "date-time" }
  }
}
```

---

## 3. Recovery Strategy Catalogue

Each strategy is fully specified below. Strategies are mutually exclusive per recovery attempt but may be sequenced across multiple attempts (up to `max_global_recovery_attempts = 3`).

| Strategy | Trigger Condition | Preconditions | Max Retries | Timeout | Risk Level | Side Effects | Success Criteria | Rollback Behavior |
|---|---|---|---|---|---|---|---|---|
| `exponential_backoff` | `rate_limit_exceeded` OR `tool_timeout` with transient indicator | `retry_count < max_op_retries`; tool is stateless or idempotent | 5 | 300 s total | LOW | None — no state mutation | Tool call succeeds within retry window | No rollback needed; retries are non-mutating |
| `controlled_retry` | `tool_timeout`, `malformed_output`, `dependency_failure` (transient) | `retry_count < 3`; execution checkpoint exists; operation is idempotent | 3 | 90 s per retry | LOW | Possible duplicate side effects if tool non-idempotent | Tool call or LLM call returns valid response | Idempotency key prevents duplication; no explicit rollback |
| `alternative_tool_selection` | `auth_failure`, `dependency_failure` (persistent), `tool_timeout` after backoff | Alternative tool registered for same capability; agent config lists fallback tools | 1 | 60 s | MEDIUM | May produce slightly different output format | Alternative tool succeeds and output passes schema validation | Revert to primary tool on next execution if alternative also fails |
| `model_fallback` | `context_overflow`, `malformed_output` (persistent), LLM API unavailable | Fallback model registered (e.g., qwen2.5:1.5b→qwen2.5:3b→CPU-fallback→gemini-flash); `budget_remaining > fallback_cost` | 2 | 120 s | MEDIUM | Different output quality; potential capability regression | LLM produces valid structured output | Record fallback usage; alert engineer; restore primary model on next run |
| `prompt_adjustment` | `malformed_output`, `invalid_tool_args` (LLM-generated args) | LLM step is re-entrant; original prompt identified in execution history | 3 | 60 s | LOW | Modified prompt logged permanently | LLM output passes schema validation | Restore original prompt template on rollback |
| `context_compression` | `context_overflow` | Execution has ≥ 10 prior steps (sufficient history to summarise) | 1 | 30 s | LOW | Older context detail lost; may affect recall | Compressed context fits within model context window; execution resumes | Cannot restore lost context detail; checkpoint preserves pre-compression state |
| `checkpoint_restoration` | `unexpected_termination`, `excessive_retries`, `dependency_failure` (after retries exhausted) | Checkpoint exists for the execution; checkpoint age < `max_checkpoint_age_s` (default 3600 s) | 1 | 60 s | MEDIUM | Re-executes steps from checkpoint; potential duplicate side effects | Execution resumes from checkpoint step; subsequent steps complete | Roll back to previous checkpoint if second restoration also fails |
| `task_replanning` | `repeated_tool_calls` (loop detected), `excessive_retries`, `malformed_output` (all retries exhausted) | LLM planner available; execution has clear task objective in metadata | 2 | 180 s | HIGH | Generates new execution plan; existing partial results may be discarded | New plan executes without repeating failed pattern; objective achieved | Restore pre-replan state from checkpoint; escalate to human if second replan fails |
| `execution_rollback` | CRITICAL failures; `auth_failure` (irreversible side effects suspected); operator-requested | All external mutations have idempotency keys recorded; rollback handlers registered | 1 | 300 s | HIGH | Reverses external mutations (API calls, DB writes); may cause data inconsistency if partial | All recorded mutations reversed; execution status = "ROLLED_BACK" | No further rollback (rollback itself is the final state); alert engineer |

### Strategy Detail Notes

**`exponential_backoff` Timing Formula:**
```
delay_ms = min(base_delay_ms * (2 ^ attempt), max_delay_ms) + jitter_ms
# where: base_delay_ms=1000, max_delay_ms=60000, jitter_ms=random(0, 1000)
```

**`model_fallback` Cascade (calibrated for GTX 1650 / 4 GB VRAM):**
```
Primary:    qwen2.5:1.5b-instruct-q4_K_M  (local Ollama, ~900 MB VRAM, MVP default)
  → Fallback 1: qwen2.5:3b-instruct-q4_K_M  (local Ollama, ~2.0 GB VRAM, only if VRAM budget permits)
  → Fallback 2: CPU mode (same qwen2.5:1.5b on CPU, ~8-15 tok/s, fully functional)
  → Fallback 3: gemini-flash (remote, opt-in, requires GEMINI_API_KEY)
  → ESCALATE if all exhausted
```
> **Retired models:** `llama3:8b` (~5 GB VRAM, exceeds GTX 1650 budget) and `phi3:mini` have been removed from the default cascade. Do not reintroduce without VRAM validation.

**`context_compression` Algorithm:**
1. Extract the last N complete reasoning steps (N = configurable, default 5).
2. Summarise steps 1 through (total - N) into a single "execution summary" block via LLM call (uses a separate short-context model to avoid recursion).
3. Reconstruct prompt: `[system] + [execution_summary] + [last_N_steps] + [current_task]`.
4. Token count verification before submission.

---

## 4. Recovery Decision Logic

### 4.1 Flowchart Description

The decision tree takes as input: `(failure_type, severity, retry_count, budget_remaining)` and outputs a `RecoveryDecision` containing the selected strategy, estimated cost, and whether human approval is required.

```
START: Failure detected
  │
  ├─ [severity = CRITICAL]?
  │     ├─ YES → Is failure type in {unexpected_termination, excessive_retries}?
  │     │           ├─ YES → checkpoint_restoration → if fails → escalate_to_human
  │     │           └─ NO  → execution_rollback (requires human approval)
  │     │
  │     └─ NO (severity = HIGH | MEDIUM | LOW)
  │           │
  │           ├─ [budget_remaining < MIN_RECOVERY_BUDGET]?
  │           │     └─ YES → escalate_to_human (budget exhausted)
  │           │
  │           ├─ [retry_count >= MAX_GLOBAL_RECOVERY_ATTEMPTS (3)]?
  │           │     └─ YES → escalate_to_human (retries exhausted)
  │           │
  │           └─ Select strategy by failure_type:
  │                 ├─ rate_limit_exceeded    → exponential_backoff
  │                 ├─ tool_timeout           → exponential_backoff → controlled_retry
  │                 ├─ auth_failure           → alternative_tool_selection → escalate_to_human
  │                 ├─ context_overflow       → context_compression → model_fallback
  │                 ├─ repeated_tool_calls    → task_replanning (HIGH risk → approval check)
  │                 ├─ malformed_output       → prompt_adjustment → model_fallback
  │                 ├─ invalid_tool_args      → prompt_adjustment → controlled_retry
  │                 ├─ dependency_failure     → exponential_backoff → alternative_tool_selection
  │                 ├─ latency_anomaly        → controlled_retry (with timeout extension)
  │                 └─ unexpected_termination → checkpoint_restoration → escalate_to_human
  │
  ├─ [selected strategy risk_level = HIGH]?
  │     └─ YES → Trigger human approval workflow (see §8)
  │
  └─ Execute strategy → Verify (see §6) → Update retry_count → Loop or DONE
```

### 4.2 Pseudocode

```python
@dataclass
class RecoveryDecision:
    strategy: str
    requires_approval: bool
    estimated_token_cost: int
    escalate: bool
    reason: str

def decide_recovery(
    failure_type: str,
    severity: str,
    retry_count: int,
    budget_remaining: int,
    execution_context: ExecutionContext
) -> RecoveryDecision:

    # --- Hard stops ---
    if budget_remaining < MIN_RECOVERY_BUDGET_TOKENS:
        return RecoveryDecision(
            strategy="none", requires_approval=False,
            estimated_token_cost=0, escalate=True,
            reason="Recovery budget exhausted"
        )

    if retry_count >= MAX_GLOBAL_RECOVERY_ATTEMPTS:
        return RecoveryDecision(
            strategy="none", requires_approval=False,
            estimated_token_cost=0, escalate=True,
            reason=f"Max recovery attempts ({MAX_GLOBAL_RECOVERY_ATTEMPTS}) reached"
        )

    # --- Circuit breaker ---
    if circuit_breaker.is_open(execution_context.execution_id):
        return RecoveryDecision(
            strategy="none", requires_approval=False,
            estimated_token_cost=0, escalate=True,
            reason="Circuit breaker open: consecutive failures exceeded threshold"
        )

    # --- CRITICAL severity ---
    if severity == "CRITICAL":
        if failure_type in ("unexpected_termination", "excessive_retries"):
            if execution_context.has_checkpoint():
                return RecoveryDecision(
                    strategy="checkpoint_restoration",
                    requires_approval=False,
                    estimated_token_cost=CHECKPOINT_RESTORE_COST,
                    escalate=False, reason="Restoring from last checkpoint"
                )
        return RecoveryDecision(
            strategy="execution_rollback",
            requires_approval=True,  # always requires approval
            estimated_token_cost=ROLLBACK_COST,
            escalate=False, reason="CRITICAL failure: rollback with human approval"
        )

    # --- Strategy lookup table ---
    STRATEGY_MAP = {
        "rate_limit_exceeded":  _backoff_strategy,
        "tool_timeout":         _timeout_strategy,
        "auth_failure":         _auth_strategy,
        "context_overflow":     _overflow_strategy,
        "repeated_tool_calls":  _loop_strategy,
        "malformed_output":     _output_strategy,
        "invalid_tool_args":    _args_strategy,
        "dependency_failure":   _dependency_strategy,
        "latency_anomaly":      _latency_strategy,
        "unexpected_termination": _termination_strategy,
        "unknown":              _unknown_strategy,
    }

    strategy_fn = STRATEGY_MAP.get(failure_type, _unknown_strategy)
    decision = strategy_fn(retry_count, execution_context, budget_remaining)

    # --- Approval gate ---
    strategy_config = STRATEGY_CATALOGUE[decision.strategy]
    if strategy_config.risk_level == "HIGH":
        decision.requires_approval = True

    return decision


# --- Example strategy functions ---

def _backoff_strategy(retry_count, ctx, budget) -> RecoveryDecision:
    return RecoveryDecision(
        strategy="exponential_backoff",
        requires_approval=False,
        estimated_token_cost=0,  # no LLM calls needed
        escalate=False,
        reason=f"Rate limit: attempt {retry_count + 1} with exponential backoff"
    )

def _overflow_strategy(retry_count, ctx, budget) -> RecoveryDecision:
    if retry_count == 0:
        return RecoveryDecision(
            strategy="context_compression", requires_approval=False,
            estimated_token_cost=COMPRESSION_COST, escalate=False,
            reason="Context overflow: compressing history"
        )
    # Second attempt: escalate to model fallback
    return RecoveryDecision(
        strategy="model_fallback", requires_approval=False,
        estimated_token_cost=FALLBACK_MODEL_COST, escalate=False,
        reason="Context overflow persists: switching to smaller model"
    )

def _loop_strategy(retry_count, ctx, budget) -> RecoveryDecision:
    return RecoveryDecision(
        strategy="task_replanning", requires_approval=True,
        estimated_token_cost=REPLAN_COST, escalate=False,
        reason="Loop detected: generating alternative execution plan (HIGH risk)"
    )
```

---

## 5. Retry and Rollback Strategy

### 5.1 Global Recovery Limits

```python
MAX_GLOBAL_RECOVERY_ATTEMPTS = 3       # Per execution lifetime
MAX_OP_RETRIES = 5                     # Per individual operation (tool call or LLM call)
MIN_RECOVERY_BUDGET_TOKENS = 500       # Minimum remaining budget to attempt recovery
DEFAULT_RECOVERY_BUDGET_TOKENS = 10_000  # Configurable per agent profile
```

The `retry_count` counter is scoped to the **execution** (not the operation). It increments each time the Recovery Engine selects and executes any strategy. When `retry_count >= MAX_GLOBAL_RECOVERY_ATTEMPTS`, the execution is escalated regardless of remaining budget.

### 5.2 Recovery Budget Enforcement

```python
@dataclass
class RecoveryBudget:
    max_tokens: int        # Total token budget for all recovery operations
    used_tokens: int = 0   # Accumulated token usage
    max_wall_time_s: int = 600  # Total wall-clock time cap

    def can_afford(self, estimated_cost: int) -> bool:
        return (self.used_tokens + estimated_cost) <= self.max_tokens

    def charge(self, actual_cost: int):
        self.used_tokens += actual_cost
        if self.used_tokens > self.max_tokens:
            raise RecoveryBudgetExhaustedError(
                f"Recovery budget exceeded: {self.used_tokens}/{self.max_tokens} tokens"
            )
```

Budget is stored in Redis with TTL matching execution lifetime. Each recovery action records its token cost atomically via Redis `INCRBY` on key `recovery:budget:{execution_id}`.

### 5.3 Idempotency Controls

External side-effect prevention follows these rules:

1. **Idempotency Key Generation:** Every tool call that may mutate external state is assigned an idempotency key: `idem:{execution_id}:{step_id}:{tool_name}:{args_hash}`.
2. **Key Storage:** Keys are stored in Redis with TTL = 24 hours.
3. **Pre-call Check:** Before executing any mutating tool call, the engine checks Redis for the idempotency key. If present, the previous response is returned without re-executing.
4. **Idempotent Tool Classification:** Each tool registration includes `is_idempotent: bool`. Non-idempotent tools (e.g., `send_email`, `charge_payment`) require the idempotency key mechanism AND human approval before retry.
5. **Rollback Handler Registration:** Non-idempotent tools must register a `rollback_fn` that undoes the external effect. This is called during `execution_rollback`.

### 5.4 Checkpoint Design

**What State is Saved:**

```json
{
  "checkpoint_id": "uuid",
  "execution_id": "uuid",
  "checkpoint_at_step": 7,
  "saved_at": "ISO8601",
  "agent_state": {
    "task_objective": "string",
    "completed_steps": [
      {
        "step_number": 1,
        "step_type": "tool|llm",
        "input": "...",
        "output": "...",
        "tool_name": "...|null"
      }
    ],
    "current_context_window": "serialised_messages_array",
    "tool_results_cache": { "tool_call_id": "result" },
    "external_mutation_log": [
      { "idempotency_key": "...", "tool_name": "...", "result": "..." }
    ]
  },
  "resource_state": {
    "tokens_used": 4096,
    "tool_calls_made": 7,
    "recovery_attempts": 1
  }
}
```

**When Checkpoints are Created:**
- After every **5 successful steps** (configurable via `checkpoint_interval_steps`, default 5).
- Immediately before any HIGH-risk recovery action.
- Immediately after a successful recovery verification.

**Checkpoint Storage:** PostgreSQL `execution_checkpoints` table (JSONB column) with an index on `(execution_id, checkpoint_at_step)`. Latest checkpoint fetched via: `ORDER BY checkpoint_at_step DESC LIMIT 1`.

**Checkpoint Restoration:**
1. Load checkpoint from DB.
2. Validate checkpoint age < `max_checkpoint_age_s`.
3. Reconstruct agent context from `completed_steps` + `current_context_window`.
4. Replay from `checkpoint_at_step + 1`, using `tool_results_cache` to skip re-executing already-successful tool calls.
5. Apply idempotency keys from `external_mutation_log` to prevent duplicate side effects.

---

## 6. Recovery Verification

### 6.1 Definition of Success

Recovery is **successful** if and only if:

> The original task objective (as recorded in `executions.task_id` metadata) is achieved — not merely that the agent process is running or that the last tool call returned 200.

This means verification is **objective-aware**, not just health-check-aware. The agent must produce its final output and that output must pass validation.

### 6.2 Verification Methods

**Method 1: Output Validation**
- The final step output is validated against the task's declared output schema (registered with the agent definition).
- Schema validation uses Pydantic for structured types or regex patterns for text outputs.
- If the output schema is not declared, a non-empty, non-error output is accepted as a soft verification.

**Method 2: Tool Call Success Check**
- All tool calls in the resumed execution (post-recovery) must have `success = true`.
- Any failed tool call in the post-recovery window resets the verification to FAILED.

**Method 3: LLM Outcome Verification**
- Invoked only when output schema is not declared OR when output validation is ambiguous.
- Uses a lightweight verification prompt:
  ```
  System: Verify whether the following agent output achieves the stated task objective.
  Reply with JSON: {"achieved": true|false, "confidence": 0.0-1.0, "reason": "..."}

  Task Objective: {task_objective}
  Agent Output: {final_output}
  ```
- If `achieved = false` OR `confidence < 0.70`, verification is marked FAILED.

**Method 4: Execution State Check**
- `executions.status` must transition to `"COMPLETED"` within the verification window.
- Any status of `"FAILED"`, `"TERMINATED"`, or `"TIMED_OUT"` is an immediate FAILED verdict.

### 6.3 Verification Timeout and Fallback

```python
VERIFICATION_TIMEOUT_MS = 15_000  # 15 seconds for all verification checks

async def verify_recovery(execution_id: str, task_objective: str) -> VerificationResult:
    try:
        async with asyncio.timeout(VERIFICATION_TIMEOUT_MS / 1000):
            output_ok = await validate_output(execution_id)
            tools_ok = await check_tool_success(execution_id)
            objective_ok = await llm_verify_objective(execution_id, task_objective)
            status_ok = await check_execution_status(execution_id)

            success = output_ok and tools_ok and objective_ok and status_ok
            return VerificationResult(success=success, methods_passed=[...])

    except asyncio.TimeoutError:
        # Fallback: conservative — treat as failed unless status is COMPLETED
        status = await get_execution_status(execution_id)
        if status == "COMPLETED":
            return VerificationResult(
                success=True,
                methods_passed=["status_check"],
                note="Partial verification (timeout); only status checked"
            )
        return VerificationResult(
            success=False,
            methods_passed=[],
            note="Verification timed out; treating as failed for safety"
        )
```

---

## 7. Safety Controls

### 7.1 Circuit Breaker Pattern

The circuit breaker prevents runaway recovery loops by tracking consecutive failures per execution.

```python
@dataclass
class CircuitBreaker:
    failure_threshold: int = 3           # Consecutive failures before opening
    recovery_timeout_s: int = 300        # Time to wait before half-open state
    execution_id: str = ""

    # States: CLOSED (normal), OPEN (blocking), HALF_OPEN (testing)
    state: str = "CLOSED"
    consecutive_failures: int = 0
    opened_at: datetime | None = None

    def record_failure(self):
        self.consecutive_failures += 1
        if self.consecutive_failures >= self.failure_threshold:
            self.state = "OPEN"
            self.opened_at = datetime.utcnow()
            # Publish to Redis for observability
            redis.publish(f"circuit_breaker:{self.execution_id}", "OPENED")

    def record_success(self):
        self.consecutive_failures = 0
        self.state = "CLOSED"

    def is_open(self) -> bool:
        if self.state == "OPEN":
            if (datetime.utcnow() - self.opened_at).seconds >= self.recovery_timeout_s:
                self.state = "HALF_OPEN"
                return False  # Allow one test through
            return True
        return False
```

Circuit breaker state is persisted in Redis (`circuit_breaker:{execution_id}` hash) so it survives process restarts.

### 7.2 Recovery Loop Prevention

Before each recovery attempt, the engine fingerprints the execution state:

```python
def compute_state_fingerprint(execution_context: ExecutionContext) -> str:
    """
    Hash of: last 5 tool calls (name + args), current retry_count,
    last error type, token count, active strategy
    """
    state_repr = {
        "recent_tool_calls": [
            (tc.tool_name, tc.arguments_hash)
            for tc in execution_context.last_n_tool_calls(5)
        ],
        "retry_count": execution_context.retry_count,
        "last_error_type": execution_context.last_error_type,
        "token_count": execution_context.current_token_count,
        "active_strategy": execution_context.active_strategy
    }
    return hashlib.sha256(json.dumps(state_repr, sort_keys=True).encode()).hexdigest()
```

If the fingerprint matches a previously-seen fingerprint for this execution, the recovery is **aborted** as a loop is detected, the circuit breaker's failure count is incremented, and the execution is escalated to human review.

Fingerprints are stored in a Redis `SET` keyed `loop_guard:{execution_id}` with TTL matching execution lifetime.

### 7.3 API Cost Budget Enforcement

```python
API_COST_LIMITS = {
    "per_execution_usd": 0.50,         # Hard stop per execution
    "per_recovery_action_usd": 0.10,   # Hard stop per recovery action
    "daily_total_usd": 50.00,          # System-wide daily cap
}

class CostGuard:
    def __init__(self, redis_client, limits: dict):
        self.redis = redis_client
        self.limits = limits

    def check_and_charge(self, execution_id: str, estimated_usd: float, action: str):
        # Atomic check-and-increment using Redis MULTI/EXEC
        with self.redis.pipeline() as pipe:
            pipe.watch(f"cost:{execution_id}")
            current = float(pipe.get(f"cost:{execution_id}") or 0)
            if current + estimated_usd > self.limits["per_execution_usd"]:
                raise CostBudgetExhaustedError(
                    f"Execution cost budget exceeded: ${current:.4f} + ${estimated_usd:.4f}"
                )
            pipe.multi()
            pipe.incrbyfloat(f"cost:{execution_id}", estimated_usd)
            pipe.execute()
```

### 7.4 Sandboxed Tool Execution

**Tool Permission Model:**

Each tool is assigned a permission tier at registration:

| Tier | Permission Level | Examples | Sandbox Level |
|---|---|---|---|
| T0 | READ_ONLY | `search_web`, `read_file`, `query_db` | Unrestricted |
| T1 | WRITE_LOCAL | `write_file`, `update_cache` | Process sandbox (no network) |
| T2 | WRITE_EXTERNAL | `send_email`, `post_api`, `update_db` | Requires idempotency key; logged |
| T3 | DESTRUCTIVE | `delete_resource`, `charge_payment` | Requires human approval always |

**Tool Deny-List (always blocked in recovery context):**

```python
RECOVERY_TOOL_DENY_LIST = {
    "charge_payment",
    "delete_database",
    "drop_table",
    "send_mass_email",
    "modify_production_config",
    "disable_auth",
    "grant_admin_access",
}
```

Tools on the deny-list cannot be invoked during recovery regardless of approval status. If a recovery strategy would require a deny-listed tool, the strategy is rejected and the execution is escalated.

### 7.5 Idempotency Keys for External Calls

All T2 and T3 tool calls during recovery must include an idempotency key in the HTTP request (via `Idempotency-Key` header or body field, depending on the target API). The key format is:

```
idem:{execution_id}:{recovery_attempt}:{step_id}:{tool_name}:{sha256(args)[:8]}
```

The key and its result are stored in Redis with 24-hour TTL. On retry, if the key exists, the stored result is returned without making the external call.

---

## 8. Human Approval Workflow

### 8.1 Actions Requiring Approval

Human approval is **mandatory** before executing any action that meets one or more of these criteria:

| Criterion | Examples |
|---|---|
| `risk_level = HIGH` | `task_replanning`, `execution_rollback` |
| Irreversible external mutations | Any T3 tool call; `execution_rollback` with external side effects |
| Confidence < 0.50 | Low-confidence RCA where auto-recovery could worsen state |
| `auth_failure` on critical service | Rotating production credentials |
| Execution has already failed recovery 2× | Third attempt of any strategy |

### 8.2 Approval Request Format

```json
{
  "approval_request_id": "uuid",
  "execution_id": "uuid",
  "requested_at": "ISO8601",
  "expires_at": "ISO8601",
  "requestor": "recovery-engine-v1",
  "action": {
    "strategy": "task_replanning",
    "description": "Generate a new execution plan to break detected loop (3 identical tool calls)",
    "risk_level": "HIGH",
    "estimated_token_cost": 2000,
    "estimated_cost_usd": 0.04,
    "side_effects": [
      "Existing partial results from steps 1-7 may be discarded",
      "New plan may select different tools"
    ],
    "rollback_available": true,
    "rollback_description": "Restore checkpoint from step 5"
  },
  "rca_summary": {
    "failure_type": "repeated_tool_calls",
    "confidence": 0.98,
    "root_cause": "Tool 'search_web' called with identical arguments 3 times; loop detected"
  },
  "approval_options": ["APPROVE", "REJECT", "APPROVE_WITH_MODIFICATION"],
  "default_on_timeout": "REJECT"
}
```

### 8.3 Timeout Behavior

- **Approval timeout:** Default **10 minutes** (configurable per agent profile via `approval_timeout_minutes`).
- **On timeout:** Default action is **REJECT** (do not proceed). The execution is marked `"AWAITING_HUMAN_APPROVAL_TIMEOUT"` and escalated to the on-call engineer channel.
- **Never** proceed with a HIGH-risk or irreversible action without explicit approval, even if the approval UI is unavailable.
- If the approval system itself is unreachable (e.g., notification service down), the execution is halted and an alert is sent via secondary channel (email/PagerDuty).

### 8.4 Audit Trail Requirements

Every approval event (request, approval, rejection, timeout) must be recorded in the `audit_log` table with the following fields:

```json
{
  "log_id": "uuid",
  "entity_type": "recovery_action",
  "entity_id": "action_id",
  "action": "APPROVAL_REQUESTED | APPROVED | REJECTED | TIMED_OUT",
  "actor": "user_id | system",
  "details": {
    "approval_request_id": "uuid",
    "strategy": "task_replanning",
    "approver_role": "ENGINEER | ADMIN",
    "reason": "user-provided justification or null",
    "ip_address": "...",
    "user_agent": "..."
  },
  "created_at": "ISO8601"
}
```

Audit logs are **immutable** (append-only), **retained for 90 days** minimum, and **exported to external SIEM** (configurable). They are queryable via the Admin API (see API_DESIGN.md §9) but cannot be modified or deleted through any API endpoint.

---

*End of RECOVERY_ENGINE_DESIGN.md*
