# RCA Evidence & Report Schema (`Task 1.5.1`)

## 1. Evidence Provenance (`EvidenceItem`)
Every evidence item collected by `EvidenceCollector` (`backend/app/services/rca/evidence_collector.py`) is traceable to its PostgreSQL source record:
- `evidence_id`: Deterministic handle (e.g., `ev_exec_start`, `ev_step_2`, `ev_tool_1`, `ev_telem_3`, `ev_shadow_pred`).
- `evidence_type`: `execution_metadata`, `execution_error`, `execution_step`, `tool_call`, `telemetry_event`, or `shadow_prediction`.
- `source_table` & `source_record_id`: Exact PostgreSQL table and UUID primary key.
- `timestamp`: UTC timestamp of the observation.
- `relation_to_failure`: `pre_failure`, `at_failure`, `post_failure`, `in_flight_checkpoint`, or `context`.

## 2. Timestamp & Cutoff Rules
- **Confirmed RCA:** Collects all execution evidence and tags events relative to the earliest observed failure (`pre_failure`, `at_failure`, `post_failure`).
- **Predictive RCA:** Enforces `step_end <= cutoff_at`, `tc_avail <= cutoff_at`, and `telemetry.created_at <= cutoff_at`. Terminal `executions.status` and `completed_at` are masked as `"in_flight"` when `completed_at > cutoff_at` or `None`.
- **Known Limitation:** `telemetry_events` lacks an `ingested_at` column; event ordering filters by `created_at <= cutoff_at`.

## 3. Confidence Interpretation
`confidence` (`0.0–1.0`) reflects heuristic rule strength and evidence completeness, **not** a calibrated statistical probability.

