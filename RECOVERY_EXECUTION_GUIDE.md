# Controlled Recovery Execution Guide (`Task 1.6.2`)

> **Scope:** Sandboxed, approval-bound simulator recovery execution ONLY.  
> **Safety Invariant:** Global kill switch `RECOVERY_EXECUTION_ENABLED` defaults to `false`, and `AUTONOMOUS_EXECUTION_ENABLED` remains `false`. Production execution is NOT supported.

---

## 1. Adapter Architecture & Supported Strategies
`RecoveryAdapterRegistry` (`backend/app/services/recovery/execution_adapters.py`) enforces an explicit allowlist over `SimulatorSandboxState`:
- **Supported (6):** `retry_bounded_backoff`, `retry_exponential_backoff`, `apply_cooldown_and_reduce_rate` (reversible), `switch_alternative_tool` (reversible, requires `FallbackRegistry`), `suspend_tool_and_inspect` (reversible), `manual_investigation`.
- **Intentionally Unsupported:** `halt_and_enforce_step_limit`, `reduce_concurrency_and_pause_noncritical`, `selective_failed_step_retry_review`, `switch_fallback_endpoint`, `retry_with_response_validation`, `check_dependency_and_defer` (return `skipped` without executing).

## 2. Approval Binding, Dry-Run, Verification & Rollback
- **Dry-Run (`POST /api/v1/recovery/proposals/{id}/dry-run`):** Available even when execution is disabled; validates eligibility and preconditions with zero sandbox or execution mutations.
- **Execution (`POST /api/v1/recovery/proposals/{id}/execute`):** Checks `recovery_execution_enabled`, `proposal_status == "approved"`, `risk_level != "CRITICAL"`, `content_hash`, expiration, `idempotency_key`, and `uq_recovery_actions_active_proposal` before running the registered simulator adapter with bounded retries and timeout (`recovery_execution_timeout_seconds`).
- **Verification (`RecoveryVerificationService`):** Independently inspects `SimulatorSandboxState` (`verified_success`, `verified_failure`, `inconclusive`, `not_applicable`).
- **Rollback (`POST /api/v1/recovery/executions/{id}/rollback`):** Supported only for reversible sandbox adapters (`apply_cooldown_and_reduce_rate`, `switch_alternative_tool`, `suspend_tool_and_inspect`), restoring `prior_state` and verifying restoration.

## 3. Windows `.venv` Verification Commands
- **Migrations:** `Push-Location backend; ..\.venv\Scripts\alembic.exe upgrade head; Pop-Location`
- **Focused Tests:** `.\.venv\Scripts\python.exe -m pytest backend/tests/unit/test_recovery_execution_adapters.py backend/tests/integration/test_recovery_execution_api.py -v --tb=short`
- **Full Suite:** `.\.venv\Scripts\python.exe -m pytest backend/tests -v --tb=short`

