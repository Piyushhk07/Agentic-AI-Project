# Controlled Recovery Execution Guide (`Task 1.6.2`)

> **Scope:** Sandboxed, approval-bound simulator recovery execution ONLY.  
> **Safety Invariant:** Global kill switch `RECOVERY_EXECUTION_ENABLED` defaults to `false`, and `AUTONOMOUS_EXECUTION_ENABLED` remains `false`. Production execution is NOT supported.

---

## 1. Adapter Architecture & Supported Strategies
`RecoveryAdapterRegistry` (`backend/app/services/recovery/execution_adapters.py`) enforces an explicit allowlist over `SimulatorSandboxState`:
- **Supported (6):** `retry_bounded_backoff`, `retry_exponential_backoff`, `apply_cooldown_and_reduce_rate` (reversible), `switch_alternative_tool` (reversible, requires `FallbackRegistry`), `suspend_tool_and_inspect` (reversible), `manual_investigation`.
- **Intentionally Unsupported:** `halt_and_enforce_step_limit`, `reduce_concurrency_and_pause_noncritical`, `selective_failed_step_retry_review`, `switch_fallback_endpoint`, `retry_with_response_validation`, `check_dependency_and_defer` (return `skipped` without executing).

## 2. Persistent State, Approval Binding, Verification & Rollback (`Task 1.6.2.1`)
- **Persistent Simulator State (`simulator_states`):** Backed by PostgreSQL (`PersistentSimulatorStateStore`) with `state_version` optimistic concurrency control and `SELECT ... FOR UPDATE` row locking. Expired cooldowns and tool suspensions are pruned automatically.
- **Immutable Approvals (`recovery_approvals`):** Execution requires a valid `RecoveryApproval(approval_type='execution')` matching `proposal_id`, `proposal_version`, `approved_content_hash`, and `reviewer_id`. Rollback requires a separate `RecoveryApproval(approval_type='rollback')` via `POST /api/v1/recovery/executions/{id}/approve-rollback` and verifies `current.state_version == action.post_state_version`.
- **Reconciliation (`POST /api/v1/recovery/executions/{id}/reconcile`):** Reconciles interrupted actions against `simulator_states` (`already_committed_succeeded`, `safe_to_retry`, `requires_manual_intervention`, `state_conflict`, `unknown_outcome`).
- **Dry-Run (`POST /api/v1/recovery/proposals/{id}/dry-run`):** Available even when execution is disabled; validates eligibility and preconditions with zero sandbox or execution mutations.
- **Execution (`POST /api/v1/recovery/proposals/{id}/execute`):** Checks `recovery_execution_enabled`, `proposal_status == "approved"`, `RecoveryApproval`, `risk_level != "CRITICAL"`, `content_hash`, expiration, `idempotency_key`, and `uq_recovery_actions_active_proposal` before running the registered simulator adapter with bounded retries and timeout (`recovery_execution_timeout_seconds`).
- **Verification (`RecoveryVerificationService`):** Independently inspects `SimulatorSandboxState` (`verified_success`, `verified_failure`, `inconclusive`, `not_applicable`).
- **Rollback (`POST /api/v1/recovery/executions/{id}/rollback`):** Supported only for reversible sandbox adapters (`apply_cooldown_and_reduce_rate`, `switch_alternative_tool`, `suspend_tool_and_inspect`), restoring `prior_state` and verifying restoration.

## 3. Crash-Consistent Execution & Durable Mutation Ledger (`Task 1.6.2.2`)
- **Attempt Tracking (`recovery_execution_attempts`):** Every execution and rollback attempt receives a distinct `attempt_id`, `attempt_number`, `idempotency_key`, and `attempt_status` (`started`, `succeeded`, `failed`, `timed_out`, `cancelled`, `unknown_outcome`).
- **Durable Mutation Ledger (`simulator_mutations`):** `PersistentSimulatorStateStore.commit_mutation_with_ledger()` atomically updates `simulator_states`, increments `state_version`, and inserts a `SimulatorMutation` record in a single PostgreSQL transaction. Dry-runs create zero mutation or attempt rows.
- **Ledger-Backed Reconciliation:** `reconcile_action()` inspects `RecoveryAction`, `RecoveryExecutionAttempt`, `SimulatorMutation`, and `SimulatorState` to return `already_committed_succeeded`, `safe_to_retry`, `verification_pending`, `requires_manual_intervention`, `state_conflict`, `unknown_outcome`, or `already_reversed`.
- **Ledger-Backed Rollback:** Reversible rollbacks atomically commit a `rollback_restore` mutation and mark the original `SimulatorMutation` as `reversed` (`reversed_by_mutation_id`, `reversed_at`).
- **Health Observability:** `GET /api/v1/recovery/execution/health` exposes `total_mutations`, `committed_mutations`, `failed_mutations`, `reversed_mutations`, `unknown_outcome_mutations`, `duplicate_mutation_attempts`, `mutations_awaiting_verification`, `rollback_conflicts`, and `mutation_ledger_healthy`.

## 4. Windows `.venv` Verification Commands
- **Migrations:** `Push-Location backend; ..\.venv\Scripts\alembic.exe upgrade head; Pop-Location`
- **Focused Tests:** `.\.venv\Scripts\python.exe -m pytest backend/tests/unit/test_recovery_execution_adapters.py backend/tests/integration/test_recovery_execution_api.py -v --tb=short`
- **Full Suite:** `.\.venv\Scripts\python.exe -m pytest backend/tests -v --tb=short`

