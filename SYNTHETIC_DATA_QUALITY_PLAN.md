# Synthetic Data Quality Plan

> **Phase:** 1.4.2 (Design & Specification Only)  
> **Goal:** Verify that generated multi-agent datasets are diverse, realistic, leakage-free, and statistically usable without claiming real-world generalization.

---

## 1. Feature Diversity Checks

Verified via `DatasetValidator` (`backend/app/ml/dataset_validator.py`) plus post-generation distribution checks:
1. **Zero Constant Features:** `constant_features == []` across all 25 `FEATURE_COLUMNS` (specifically verifying `agent_type_code`, `config_key_count`, and `config_has_expected_steps` are no longer constant).
2. **Non-Degenerate Variance:** Every continuous/rate feature (`hist_failure_rate`, `hist_avg_duration_ms`, `hist_tool_avg_latency_ms`, `recent_failure_rate_1h`, etc.) has IQR > 0 across the full dataset.
3. **Agent & Tool Coverage:** All 5 `agents.type` values (`react`, `langgraph`, `openai_functions`, `crewai`, `custom`) and all 7 simulated tools appear with ≥ 100 executions / ≥ 150 tool calls each in a 2,500-execution run.

---

## 2. Label Distribution Checks

1. **Valid Binary Labels:** `target_will_fail ∈ {0, 1}` exclusively (`invalid_target_count == 0`).
2. **Non-Trivial Class Balance:** Overall `positive_class_ratio` naturally emerges in `[0.12, 0.35]` (realistic failure prevalence without hard-forcing an artificial 50/50 split).
3. **Per-Split Minimums (Post-Purging):**
   - Purged `train`: ≥ 1,000 rows, ≥ 150 positive examples.
   - Purged `val`: ≥ 200 rows, ≥ 30 positive examples.
   - Purged `test`: ≥ 200 rows, ≥ 30 positive examples.
   - Zero single-class or empty split warnings in `manifest.json` (`split_warnings == []`).
4. **Excluded Status Accounting:** `cancelled` (~2–3%) and `running` (~1–2%) rows are excluded cleanly by `PointInTimeFeatureBuilder` and explicitly accounted for in `quality_report.json`.

---

## 3. Temporal Coverage Checks

1. **Multi-Week Span:** `max(prediction_time) - min(prediction_time) >= 21 days`.
2. **Diurnal & Weekly Coverage:** All 24 UTC hours (`0..23`) and all 7 days of week (`0..6`) are represented, with measurable peak-vs-trough volume ratio (`>= 2.0x`).
3. **Timestamp Consistency:**
   - Every eligible execution satisfies `started_at <= completed_at`.
   - Every `ToolCall.called_at` lies within its parent execution `[started_at, completed_at]`.
   - Every `TelemetryEvent.created_at` lies within `[execution.started_at, execution.completed_at]`.
4. **Purge Integrity:**
   - `max(train.completed_at) < min(val.prediction_time)`.
   - `max(val.completed_at) < min(test.prediction_time)`.

---

## 4. Leakage & Duplicate Checks

1. **Automated Leakage Guard:** `leakage_columns_detected == []` via `assert_no_leakage()` and `DatasetValidator`.
2. **Neutral Identifiers:** `task_id` values contain zero scenario substrings (`"timeout"`, `"rate_limit"`, `"failure"`, etc.).
3. **No Single-Feature Shortcut:** Audit single-feature ROC-AUC / mutual information on `train`; no single feature should trivially separate `target_will_fail` with AUC > 0.95 (confirms near-miss & recovery scenarios overlap realistically with failures).
4. **Zero Duplicates:** `duplicate_execution_ids == 0` in `quality_report.json` and zero `execution_id` overlap across `train.csv`, `val.csv`, `test.csv`.

---

## 5. Realism & Reproducibility Checks

1. **Deterministic Seed Check:** Running the generator twice with `--seed 42` on a clean DB produces identical `dataset_sha256` hashes (for identical `base_end_time`).
2. **Near-Miss Overlap Check:** At least 15% of `succeeded` (`0`) executions exhibit ≥ 1 warning/retry/latency-spike event (`slow_success`, `recovery_after_transient_failure`, `near_miss_degradation`).
3. **Missingness & Infinites:** `missing_value_counts == {}` and `infinite_value_counts == {}` after pipeline imputation.

---

## 6. Acceptance Criteria Summary

A generated synthetic dataset is **accepted for Task 1.4.3 (Model Training)** only if:
- `quality_report.is_valid == True`
- `constant_features == []`
- `split_warnings == []`
- `val.positives >= 30` and `test.positives >= 30`
- `max(train.completed_at) < min(val.prediction_time)` and `max(val.completed_at) < min(test.prediction_time)`
- `leakage_columns_detected == []` and `duplicate_execution_ids == 0`.

