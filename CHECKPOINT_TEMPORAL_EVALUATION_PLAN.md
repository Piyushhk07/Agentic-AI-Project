# Checkpoint Temporal Evaluation Plan

> **Phase:** 1.4.4 (Design Only)

---

## 1. Execution-Grouped Chronological Splitting & Purging

When an execution emits up to 2 checkpoints (`early_step_2`, `mid_50pct`), **the unit of splitting is the `execution_id`**, never individual checkpoint rows:

1. **Grouping Rule:** Sort unique `execution_id`s chronologically by `(execution.started_at, execution_id)`. Assign 70% / 15% / 15% of executions to `train` / `val` / `test`. All checkpoints of an execution stay together in that execution's split.
2. **Disjointness Invariant:** `set(train.execution_id) ∩ set(val.execution_id) = ∅`, `set(val.execution_id) ∩ set(test.execution_id) = ∅`.
3. **Purging Rule (Label Availability):**
   - Training executions (and all their checkpoints) are retained **only if** `execution.completed_at < min(val.execution_started_at)`.
   - Validation executions (and all their checkpoints) are retained **only if** `execution.completed_at < min(test.execution_started_at)`.
   - Purged records are logged with explicit reasons (`train_completed_at_or_after_val_start`, `val_completed_at_or_after_test_start`).
4. **Preventing Intra-Execution Correlation Bias:**
   - **Per-Checkpoint Metrics:** Measure raw model calibration and step-level discrimination across all checkpoints (and separately for `early_step_2` vs `mid_50pct`).
   - **Per-Execution Metrics (Primary Operational Metric):** Aggregate per execution using `max(p_early, p_mid)` (any-alert) or first-alert triggering (`p >= threshold`), avoiding inflated precision/recall from counting the same failing execution twice.

---

## 2. Early-Warning & Standard Evaluation Metrics

| Metric | Scope | Purpose |
|---|---|---|
| **PR-AUC / Average Precision** | Per-checkpoint & per-execution | Primary imbalanced discrimination metric |
| **ROC-AUC** | Per-checkpoint & per-execution | Rank-ordering quality |
| **Precision, Recall, F1, FPR, Brier** | Per-checkpoint & per-execution | Calibration & threshold trade-off |
| **Lead Time Before Failure** | True Positives (`completed_at - T_first_alert`) | Median / P25 / P75 seconds of actionable warning |
| **% Failures Detected Before Completion** | Execution-level (`horizon >= H_min`) | Measures early-warning coverage |
| **False Alerts per 100 Executions** | Execution-level (`FP / total_executions * 100`) | Operational alert-fatigue budget |
| **Detection Rate at Fixed Alert Budgets** | Recall at `FPR <= 5%, 10%, 20%` (frozen on `val`) | Actionable SRE operating points |
| **Scenario & Temporal Regime Breakdown** | Audit metadata (`scenario`, `regime`, `status`) | Separates dataset shift from model failure |

