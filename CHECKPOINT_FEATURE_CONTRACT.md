# Checkpoint Feature Contract (`checkpoint_v1`)

> **Phase:** 1.4.4 (Design Only — Existing 25-feature `dataset_contract.py` remains untouched)  
> **Total Proposed Features:** **24** (strictly point-in-time provable at checkpoint timestamp $T$)

---

## 1. Point-in-Time Cutoff & Event-Time vs. Ingestion-Time Rule

For a checkpoint at timestamp $T = \text{step}_k.\text{started\_at} + \text{step}_k.\text{latency\_ms}$:
- **Execution Steps:** Only steps with `step_number <= k` AND `step.started_at + step.latency_ms <= T` are observable.
- **Tool Calls:** Only tool calls of the current execution with `called_at + latency_ms <= T` (or `step_id` in completed steps `<= k` if `latency_ms IS NULL`) are observable.
- **Telemetry Events:** Only events with `created_at <= T` **AND** (when an ingestion timestamp is tracked in real-time serving) `ingested_at <= T`. Delayed telemetry with `event_time < T` but `ingested_at > T` MUST be excluded from real-time inference at $T$.
- **Pre-Start Historical Context:** Computed using `execution.started_at` cutoff (`completed_at < execution.started_at`) so historical aggregates remain stable across checkpoints of the same execution.

---

## 2. Excluded Features (Leakage & Proxy Audit)

Explicitly **EXCLUDED** from the checkpoint feature contract:
- `agent_age_hours` (proved to be a harmful monotonic temporal proxy in Task 1.4.3.1: `r = 1.0` with time; removing it raised Test ROC-AUC from `0.5980` to `0.7303`).
- `hist_exec_count` (**Decision: EXCLUDED** — `r = 0.9307` with time in Task 1.4.3.1; caused Isolation Forest to flag `87.4%` of test rows as anomalous purely due to cumulative count growth).
- `config_key_count`, `config_has_expected_steps` (constant across synthetic agents in `v3`).
- Future steps (`step_number > k`), future tool calls, final `execution.duration_ms`, `execution.status`, `execution.error_message`, `execution.outcome`, `scenario`, and `dataset_run_id`.

---

## 3. Proposed 24-Feature Contract

| # | Feature | Category | Source Column(s) | Availability at $T$ | Missing / Edge Behavior |
|---:|---|---|---|---|---|
| 1 | `agent_type_code` | Context | `agents.type` | At `started_at` | `-1` if unknown |
| 2 | `concurrent_executions_at_t` | Context | `executions.(started_at, completed_at)` | `other.started_at <= T` and (`other.completed_at is None` or `> T`) | `0` |
| 3 | `completed_steps_so_far` | Progress | `execution_steps.step_number` | `step_number <= k` | `0` |
| 4 | `expected_steps` | Progress | `agents.config->>'expected_steps'` | At `started_at` | Archetype default if missing |
| 5 | `remaining_expected_steps` | Progress | `max(0, expected_steps - completed_steps_so_far)` | At $T$ | `0` |
| 6 | `progress_ratio` | Progress | `completed_steps_so_far / max(expected_steps, 1)` | At $T$ | `0.0` |
| 7 | `elapsed_execution_ms` | Progress | `(T - execution.started_at) * 1000` | At $T$ | `0.0` |
| 8 | `avg_step_latency_so_far_ms` | Progress | `execution_steps.latency_ms` (`<= k`) | At $T$ | `0.0` |
| 9 | `max_step_latency_so_far_ms` | Progress | `execution_steps.latency_ms` (`<= k`) | At $T$ | `0.0` |
| 10 | `tool_call_count_so_far` | Tool | `tool_calls` (`called_at + latency_ms <= T`) | At $T$ | `0` |
| 11 | `tool_failure_count_so_far` | Tool | `tool_calls.success == False` (`<= T`) | At $T$ | `0` |
| 12 | `tool_timeout_count_so_far` | Tool | `tool_calls.error_message` (`"timeout"`, `<= T`) | At $T$ | `0` |
| 13 | `tool_retry_count_so_far` | Tool | `telemetry_events` (`event_type == 'tool_retry'`, `<= T`) | At $T$ | `0` |
| 14 | `tool_success_rate_so_far` | Tool | `1 - (tool_failure_count / tool_call_count)` | At $T$ | `1.0` if 0 calls |
| 15 | `avg_tool_latency_so_far_ms` | Tool | `tool_calls.latency_ms` (non-NULL, `<= T`) | At $T$ | `0.0` |
| 16 | `max_tool_latency_so_far_ms` | Tool | `tool_calls.latency_ms` (non-NULL, `<= T`) | At $T$ | `0.0` |
| 17 | `unique_tools_used_so_far` | Tool | `COUNT(DISTINCT tool_calls.tool_name)` (`<= T`) | At $T$ | `0` |
| 18 | `error_events_so_far` | Telemetry | `telemetry_events.severity IN ('error','critical')` (`<= T`) | At $T$ | `0` |
| 19 | `warning_events_so_far` | Telemetry | `telemetry_events.severity == 'warning'` (`<= T`) | At $T$ | `0` |
| 20 | `tokens_consumed_so_far` | Telemetry | `SUM(total_tokens)` on valid `token_count` events (`<= T`) | At $T$ | `0` |
| 21 | `latency_ratio_vs_hist_baseline` | Telemetry | `avg_tool_latency_so_far_ms / max(hist_tool_avg_latency_ms, 1)` | At $T$ | `1.0` if no history |
| 22 | `hist_agent_failure_rate` | History | Same-agent executions `completed_at < execution.started_at` | Before `started_at` | `0.0` |
| 23 | `hist_tool_success_rate` | History | Same-agent tool calls `called_at + latency_ms < execution.started_at` | Before `started_at` | `1.0` |
| 24 | `recent_failure_rate_1h` | Workload | Platform-wide `completed_at in [T - 1h, T)` | Strictly `< T` | `0.0` |

