# In-Flight Failure Prediction — Architecture & System Design

> **Phase:** 1.4.4 (Design Only — No Code / Contract Changes)  
> **Hardware Baseline:** GTX 1650 (4 GB VRAM), 8 GB RAM, Intel Core i5, Windows, Docker Desktop  
> **Prerequisites:** Task 1.4.3 (`baseline_v1`) and Task 1.4.3.1 (`robustness_v1`)

---

## 1. Motivation & Lesson from Start-Time Baseline

Task 1.4.3 (`baseline_v1`) and Task 1.4.3.1 (`robustness_v1`) demonstrated that predicting failure at `execution.started_at` yields modest discrimination (`ROC-AUC = 0.5980` full 25 features; `0.7303` after removing `agent_age_hours`) because no execution-specific behavior (latency spikes, tool retries, error events, or token growth) has occurred yet.

In-flight checkpoint prediction shifts the prediction timestamp $T$ to **intermediate execution checkpoints** while the execution is still running, enabling proactive early warning and actionable lead time before terminal failure.

---

## 2. Checkpoint Policies Evaluated

| Policy | Trigger Definition | Checkpoint Timestamp $T$ | Pros | Cons | Verdict |
|---|---|---|---|---|---|
| **P1: After Step 1** | `step_number == 1` completes | `step_1.started_at + step_1.latency_ms` | Earliest possible warning | Step 1 is usually `plan` (no tool calls yet); low signal | Supplementary only |
| **P2: After Step 2** | `step_number == 2` completes | `step_2.started_at + step_2.latency_ms` | First tool/retrieval step has completed; high lead time | Short 2-step runs already terminate at step 2 | **Primary Early Checkpoint** |
| **P3: 50% Expected Steps** | `step_number == max(2, floor(0.5 * expected_steps))` | `step_k.started_at + step_k.latency_ms` | Adapts to archetype depth (`openai_functions` vs `crewai`) | Requires `expected_steps` in `Agent.config` | **Primary Mid Checkpoint** |
| **P4: After $k$ Tool Calls** | $k$-th `ToolCall` completes ($k=2$) | `tc_k.called_at + tc_k.latency_ms` | Guarantees tool telemetry is present | Undefined for steps/runs with $< 2$ tool calls | Optional fallback |

**Recommended Primary Policy (Anti-Inflation):**
Generate **at most 2 distinct checkpoints per execution**:
1. **`early_step_2`**: Immediately after `step_number == 2` completes.
2. **`mid_50pct`**: Immediately after `step_number == max(3, floor(0.5 * expected_steps))` completes (skipped if equal to step 2, preventing near-duplicate rows!).

**Deterministic Checkpoint Identity:** `checkpoint_id = uuid5(NAMESPACE_DNS, f"{execution_id}:{checkpoint_policy}:{step_number}")`.

---

## 3. System Architecture & Hardware Fit

```
Execution (in-flight)
   ├── ExecutionStep completes at T = step.started_at + step.latency_ms
   ├── ToolCall completes at called_at + latency_ms <= T
   ├── TelemetryEvent emitted & ingested before T
   │
   ▼
CheckpointFeatureBuilder (CPU-only Pandas/NumPy, strict cutoff < T)
   ├── In-flight execution progress + tool + telemetry features
   └── Pre-start historical context (completed_at < execution.started_at)
   │
   ▼
Execution-Grouped Purged Temporal Splitter (train / val / test)
   │
   ▼
CPU-only XGBoost + IsolationForest + SHAP (no LLM calls, < 200 MB RAM)
```

The existing start-time `dataset_contract.py` (25 features) and `ml/datasets/v3/` remain **completely untouched** as the start-time benchmark.

