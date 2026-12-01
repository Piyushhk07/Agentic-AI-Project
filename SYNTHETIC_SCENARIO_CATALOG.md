# Synthetic Scenario Catalogue

> **Phase:** 1.4.2 (Design & Specification Only)  
> **Scope:** 15 realistic execution scenarios for multi-agent simulation

---

## Scenario Overview Matrix

| # | Scenario ID | Target Outcome (`status`) | Primary Failure Mechanism | Near-Miss / Ambiguity Role |
|---:|---|---|---|---|
| 1 | `normal_success` | `succeeded` (0) | None | Baseline healthy behavior |
| 2 | `slow_success` | `succeeded` (0) | Elevated latency without failure | Prevents model from equating slowness with failure |
| 3 | `tool_timeout` | `timeout` (1) | Geometric latency growth exceeding tool/exec budget | Models timeout escalation |
| 4 | `api_failure` | `failed` (1) | External HTTP 5xx / network error | Models hard external dependency error |
| 5 | `rate_limit` | `failed` (1) | Repeated HTTP 429 exhausting retry budget | Models quota exhaustion |
| 6 | `repeated_tool_failures` | `failed` (1) | Consecutive tool failures across retries | Models persistent tool breakdown |
| 7 | `partial_failure` | `failed` (1) | Mid/late-step failure after earlier steps succeed | Prevents step-1-only failure bias |
| 8 | `recovery_after_transient_failure` | `succeeded` (0) | Transient error/retry resolved by fallback/retry | Teaches distinction between recovered vs terminal faults |
| 9 | `recovery_failure` | `failed` (1) | Retry/fallback attempted but still fails | Hard negative counterpart to Scenario 8 |
| 10 | `cascading_dependency_failure` | `failed` (1) | Upstream service outage triggers downstream failures | Correlated multi-step failure chain |
| 11 | `high_concurrency_workload` | `succeeded` (0) or `timeout` (1) | Queueing/latency inflation under concurrent load | Links `concurrent_executions_at_start` to risk |
| 12 | `resource_pressure` | `failed` (1) or `timeout` (1) | Memory/token pressure across steps | Models `memory_snapshot` & token spikes |
| 13 | `invalid_tool_response` | `failed` (1) | Malformed JSON / schema mismatch from tool | Models non-latency structural errors |
| 14 | `agent_reasoning_loop` | `failed` (1) or `timeout` (1) | Repeated identical plan/tool calls without progress | Models infinite reasoning loops |
| 15 | `near_miss_degradation` | `succeeded` (0) | High latency + warnings + retries that barely succeed | Critical boundary case near failure threshold |

---

## Detailed Scenario Specifications

### 1. `normal_success`
- **Generation Logic:** Executes archetype's nominal step sequence (`plan -> retrieve/tool_call -> generate -> finalize`) with log-normal latencies and occasional benign cache misses.
- **Expected Outcome:** `succeeded`.
- **Telemetry Signatures:** `execution_start`, `step_start`/`step_end`, `token_count`, `execution_end` (`severity="info"`).
- **Edge Cases:** Occasional single retry on `http_api` (~5% chance) that succeeds cleanly.

### 2. `slow_success`
- **Generation Logic:** Latency multiplier `2.0x–3.5x` applied to `retrieve` / `file_processor` / `code_exec` steps without exceeding timeout thresholds.
- **Expected Outcome:** `succeeded`.
- **Telemetry Signatures:** 1–2 `latency_spike` (`warning`) events, elevated `duration_ms`, zero `error_raised`.
- **Edge Cases:** Long-running `slow_success` crossing a split boundary tests temporal purging.

### 3. `tool_timeout`
- **Generation Logic:** Target tool (`search_web`, `http_api`, or `external_service`) experiences escalating latency (`1.5s -> 4s -> 12s`) exceeding tool timeout; retries also time out.
- **Expected Outcome:** `timeout`.
- **Telemetry Signatures:** `latency_spike`, `tool_retry` (`warning`), `model_timeout` / `error_raised` (`error`), `execution_end`.
- **Edge Cases:** Timeout occurring at step 3–5 rather than step 1; `ToolCall.error_message` contains `"timeout"`.

### 4. `api_failure`
- **Generation Logic:** `http_api` or `external_service` returns HTTP 500/502/503; execution fails after 1–2 unsuccessful retries.
- **Expected Outcome:** `failed`.
- **Telemetry Signatures:** `tool_retry`, `error_raised` (`error`), `execution_end`.
- **Edge Cases:** Immediate failure on first call vs failure after 2 retries.

### 5. `rate_limit`
- **Generation Logic:** Burst traffic or high-frequency agent triggers HTTP 429 from `http_api` or `search_web`; backoff insufficient before deadline.
- **Expected Outcome:** `failed`.
- **Telemetry Signatures:** Multiple `rate_limit_hit` (`warning`/`error`), `tool_retry`, `error_raised`, `execution_end`.
- **Edge Cases:** Rate limits clustering during peak UTC hours (10:00–16:00).

### 6. `repeated_tool_failures`
- **Generation Logic:** Agent repeatedly invokes a failing tool (`query_db` or `code_exec`) 3–5 times with identical or slightly mutated args, failing each time.
- **Expected Outcome:** `failed`.
- **Telemetry Signatures:** Multiple `tool_retry`, `error_raised` (`error`/`critical`), `execution_end`.
- **Edge Cases:** `ToolCall.latency_ms` may be small (fast fail) or `None` on aborted async call.

### 7. `partial_failure`
- **Generation Logic:** First 60–75% of steps succeed normally; final validation/aggregation step fails due to missing upstream field or DB constraint.
- **Expected Outcome:** `failed`.
- **Telemetry Signatures:** Normal `step_start`/`step_end` followed by late `error_raised` and `execution_end`.
- **Edge Cases:** Early historical telemetry looks healthy until final step fails.

### 8. `recovery_after_transient_failure`
- **Generation Logic:** Step 2 tool call fails once (429 or transient timeout), triggers `recovery_triggered` (retry with backoff or fallback to `vector_retrieve`), and remaining steps succeed.
- **Expected Outcome:** `succeeded`.
- **Telemetry Signatures:** `error_raised` or `tool_retry`, `recovery_triggered` (`info`/`warning`), `execution_end` (`info`).
- **Edge Cases:** Emits error/warning telemetry despite final `succeeded` label.

### 9. `recovery_failure`
- **Generation Logic:** Step 2 fails, triggers `recovery_triggered` (fallback tool or retry), but fallback also fails under incident conditions.
- **Expected Outcome:** `failed`.
- **Telemetry Signatures:** `tool_retry`, `recovery_triggered`, `error_raised` (`critical`), `execution_end` (`error`).
- **Edge Cases:** Shares early telemetry pattern with Scenario 8, forcing models to use historical context (`hist_failure_rate`, `recent_failure_rate_1h`) rather than single-event shortcuts.

### 10. `cascading_dependency_failure`
- **Generation Logic:** During an incident window, `external_service` outage causes `retrieve` -> `tool_call` -> `aggregate` steps to fail sequentially across `crewai` / `langgraph` workflows.
- **Expected Outcome:** `failed`.
- **Telemetry Signatures:** Correlated `error_raised`, `latency_spike`, `execution_end`.
- **Edge Cases:** Multiple concurrent executions fail together, raising `recent_failure_rate_1h`.

### 11. `high_concurrency_workload`
- **Generation Logic:** Triggered when `concurrent_executions_at_start` is high; shared `query_db` / `vector_retrieve` latencies scale with concurrency. Succeeds ~65% of the time, times out ~35%.
- **Expected Outcome:** `succeeded` or `timeout`.
- **Telemetry Signatures:** `latency_spike`, occasional `model_timeout`, elevated step latencies.
- **Edge Cases:** Probabilistic outcome based on concurrency level + random draw.

### 12. `resource_pressure`
- **Generation Logic:** Large `file_processor` or `vector_retrieve` payloads inflate token counts (`context_window_warning`) and memory snapshots (`> 85%`), leading to failure or timeout.
- **Expected Outcome:** `failed` or `timeout`.
- **Telemetry Signatures:** `memory_snapshot`, `context_window_warning`, `token_count` (high `total_tokens`), `error_raised`.
- **Edge Cases:** Some runs have missing `total_tokens` on non-`token_count` events; `token_count` events always carry valid non-negative integers.

### 13. `invalid_tool_response`
- **Generation Logic:** Tool returns quickly (`100–300 ms`) with malformed JSON or unexpected schema; `validate` step fails with parse error.
- **Expected Outcome:** `failed`.
- **Telemetry Signatures:** Normal tool latency, `error_raised` (`JSONDecodeError` / `ValidationError`), `execution_end`.
- **Edge Cases:** Low latency failure (no latency spike).

### 14. `agent_reasoning_loop`
- **Generation Logic:** `react` or `langgraph` agent repeats `plan -> tool_call -> reflect` 8–12 times with identical tool arguments until max steps or timeout is reached.
- **Expected Outcome:** `failed` or `timeout`.
- **Telemetry Signatures:** High `step_start`/`step_end` count, steady `token_count` accumulation, `context_window_warning`, `execution_end`.
- **Edge Cases:** Zero tool errors, yet execution fails due to loop/step budget exhaustion.

### 15. `near_miss_degradation`
- **Generation Logic:** Executed during degraded regime: 2+ `latency_spike` warnings, 1–2 `tool_retry` events, high token usage, yet completes just before timeout.
- **Expected Outcome:** `succeeded`.
- **Telemetry Signatures:** Closely resembles failure scenarios (`warning` + `latency_spike` + `tool_retry`) but terminates with `succeeded`.
- **Edge Cases:** Essential for calibrating probability thresholds and preventing false alarms.

