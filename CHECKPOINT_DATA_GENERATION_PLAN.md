# Checkpoint Data Generation & Integration Plan

> **Phase:** 1.4.4 (Design Only — Preserves `ml/datasets/v3/` and `baseline_v1/` untouched)

---

## 1. End-to-End Flow

```
PostgreSQL (synth-v2-20261130: Agent, Execution, ExecutionStep, ToolCall, TelemetryEvent)
        │
        ▼  (explicit dataset_run_id provenance filter, no duplicate DB tables)
CheckpointSnapshotExtractor (extracts early_step_2 & mid_50pct where completed_at > T + H_min)
        │
        ▼
CheckpointFeatureBuilder (CPU-only Pandas/NumPy, strict <= T & < started_at cutoffs)
        │
        ▼
DatasetValidator (checks 24 features, 0 NaNs/Infs, 0 duplicate checkpoint_ids, 0 leakage)
        │
        ▼
ExecutionGroupedPurgedSplitter (groups by execution_id, purges on completed_at < next_split_start)
        │
        ▼
ml/datasets/checkpoints_v1/ (dataset.csv, train.csv, val.csv, test.csv, manifest.json, quality_report.json)
```

---

## 2. Simulator & Existing Data Compatibility

- Existing `synth-v2-20261130` records in PostgreSQL **already contain** `ExecutionStep`s (`step_number`, `step_type`, `latency_ms`, `started_at`), `ToolCall`s (`called_at`, `latency_ms`, `success`, `error_message`), and `TelemetryEvent`s (`created_at`, `event_type`, `severity`, `payload`)!
- Thus `checkpoints_v1` can be extracted **directly from `synth-v2-20261130` in PostgreSQL** without re-running the 2,500-execution simulator or creating new database tables.
- **Exclusion accounting:** Executions that fail at step 1 or step 2 with `completed_at <= T_step2 + H_min` are explicitly logged as `excluded_short_execution` so early-warning coverage is reported honestly.

---

## 3. Hardware & Resource Budget

- **CPU-only:** Pandas/NumPy vectorized/indexed extraction over ~2,500 executions (~3,500–4,500 checkpoint rows), estimated `< 200 MB` RAM and `< 15 seconds` runtime on Core i5 / 8 GB RAM.
- **Zero LLM / GPU usage:** GTX 1650 (4 GB VRAM) remains completely idle.
- **Benchmark Separation:** Start-time `ml/datasets/v3/` and `ml/experiments/baseline_v1/` remain frozen as the start-time benchmark.

