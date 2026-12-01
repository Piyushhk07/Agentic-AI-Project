# Root Cause Analysis (RCA) Service

## Purpose
Investigates failed or high-risk executions using deterministic rules and local Ollama LLM reasoning (`qwen2.5:1.5b-instruct-q4_K_M`).

## Public Interface
- `RcaService.diagnose(execution_id: UUID) -> RcaReportResponse`
- `EvidenceCollector.collect_evidence(execution_id: UUID) -> EvidenceBundle`

## Configuration Consumed
- `settings.ollama_base_url`
- `settings.ollama_rca_model`
- `settings.ollama_context_length` (capped at 2048 tokens)

## Known Limitations
- Enforces single-request concurrency and 2048-token context limits to fit within GTX 1650 4 GB VRAM.

