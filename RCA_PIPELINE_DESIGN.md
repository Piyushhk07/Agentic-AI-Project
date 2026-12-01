# RCA Pipeline Design (`Task 1.5.1`)

> **Mode:** Strictly Read-Only Diagnostic Pipeline (no autonomous recovery, retries, or execution mutation).

## 1. Architecture Overview

The Root Cause Analysis (RCA) pipeline investigates:
1. **Confirmed Failures:** Terminal executions (`failed`, `timeout`) and recovered executions (`succeeded` after transient errors/retries).
2. **Predictive Risks:** In-flight executions with alerted shadow predictions (`calibrated_probability >= 0.58`), producing `provisional` reports strictly bounded by `checkpoint_timestamp`.

### Three-Layer Analysis Engine
- **Layer 1 (`RcaAnalyzer.run_deterministic`):** Explainable rule-based analysis covering `tool_timeout`, `rate_limit_exhaustion`, `repeated_tool_failures`, `invalid_tool_response`, `dependency_failure`, `api_failure`, `infinite_loop`, `resource_exhaustion`, `partial_failure`, `excessive_step_latency`, `transient_recovery`, and `predicted_risk`.
- **Layer 2 (`OllamaRcaClient`):** Optional local LLM (`qwen2.5:1.5b-instruct-q4_K_M`, `num_ctx=2048`, `num_parallel=1`) invoked only with sanitized evidence wrapped in `<untrusted_evidence>` delimiters. Falls back cleanly to Layer 1 if Ollama is unavailable or times out.
- **Layer 3 (`RcaAnalyzer.validate_llm_output`):** Rejects any LLM hypothesis citing empty or fabricated `evidence_id`s not present in the collected `EvidenceBundle`.

## 2. Provisional-to-Confirmed Lifecycle (`004_rca_provisional_lifecycle`)
- `rca_reports` enforces partial unique indexes:
  - `uq_rca_reports_confirmed_exec`: 1 `confirmed` report per `execution_id`.
  - `uq_rca_reports_predictive_exec_policy`: 1 `predictive` report per `(execution_id, checkpoint_policy)` (`early_step_2`, `mid_50pct`).
- When a `mid_50pct` predictive report or a `confirmed` report is created, prior `provisional` reports for that `execution_id` are preserved intact (retaining their original `evidence` and `evidence_cutoff_at`) and marked `rca_status="superseded"` with `superseded_by_report_id` pointing to the newer report.

## 3. Extension Point: Similar Failure Retrieval
`SimilarFailureRetriever` provides a `pgvector` cosine-similarity interface over `rca_reports.root_cause_embedding` (`Vector(384)`), excluding the current execution and enforcing `diagnosed_at < cutoff_at` in predictive mode. Because `sentence_transformers` is not installed in the current environment, vector retrieval is cleanly deferred (`[]`) without fabricating embeddings.

