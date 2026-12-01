# Task 1.6.4 — Repository & Architecture Audit

## 1. Repository & Version Baseline
- **Git Commit:** `96a2e4a` (`main` branch, clean working tree)
- **Alembic Migration Head:** `008_mutation_ledger_attempts`
- **Backend Baseline:** 237 passed, 5 warnings (`pytest backend/tests`)
- **Frontend Baseline:** 4 passed (`vitest run`), `eslint src` clean, `tsc -b && vite build` clean

## 2. Existing Architecture Summary
- **Backend (`backend/app/`):**
  - FastAPI application (`app/main.py`) with lifespan-managed `ShadowStreamWorker` and `RcaStreamWorker`.
  - PostgreSQL 16 + `pgvector` (`executions`, `execution_steps`, `tool_calls`, `telemetry_events`, `shadow_predictions`, `rca_reports`, `recovery_proposals`, `recovery_approvals`, `recovery_actions`, `recovery_execution_attempts`, `simulator_states`, `simulator_mutations`, `audit_log`).
  - Redis 7 Streams for `telemetry:events`, `telemetry:shadow_checkpoints`, and `telemetry:rca_requests`.
  - API-driven recovery execution (`RecoveryExecutionService`) with `PersistentSimulatorStateStore` (`FOR UPDATE` + `state_version`), `RecoveryAdapterRegistry` (simulator-only), `RecoveryVerificationService`, and `MutationLedgerInvariantChecker`.
- **Frontend (`frontend/src/`):**
  - React 18.3.1, TypeScript 5.7.2 (`strict: true`), Vite 6.0.6 (`/api` proxy to `127.0.0.1:8000`), Tailwind CSS 3.4.17.
  - Centralized typed client (`src/api/client.ts`, `src/api/dashboard.ts`) and 11 navigation views (`OverviewPage`, `ExecutionsPage`, `PredictionsPage`, `RcaPage`, `RecoveryCenterPage`, `ExecutionHistoryPage`, `MutationLedgerPage`, `AuditLogsPage`, `SystemHealthPage`, `DemoPage`, `SettingsPage`).

## 3. Existing Test Coverage & Gaps
- **Backend (237 tests):** Strong unit & integration coverage for telemetry, shadow predictions, RCA cutoffs, recovery planning, crash boundaries A–F, subprocess kills, multi-worker concurrency, and 12 ledger invariants.
  - **Missing:** Dedicated cross-execution approval mismatch test, modified `content_hash` / stale `proposal_version` approval/execution matrix in one audit suite, and multi-thousand-row API pagination/latency benchmarks.
- **Frontend (4 tests):** Covers overview rendering, API offline banner, `CRITICAL` blocking, and empty states.
  - **Missing:** Real browser E2E tests (Playwright), responsive viewport verification (`1440x900`, `1366x768`, `768x1024`, `390x844`), and comprehensive Vitest unit tests for approval/rejection, stale versions, dry-run, timeout/duplicate handling, rollback conflicts, and audit filtering.

## 4. Known Risks
1. **Development-Only Reviewer Identity (`X-Reviewer-Id`):** `get_development_reviewer` (`backend/app/core/dependencies.py`) trusts `X-Reviewer-Id` when no Bearer token is supplied. Any client with network access can supply an arbitrary reviewer name.
2. **CORS Configuration:** `allow_methods=["*"]`, `allow_headers=["*"]` with `settings.allowed_origins`.
3. **Dataset Scale Latency:** Unindexed `ORDER BY created_at DESC` / `COUNT(*)` queries on `executions`, `telemetry_events`, `simulator_mutations`, and `audit_log` need empirical measurement at 1,000–10,000 rows.

## 5. Proposed Validation Strategy
1. **Playwright Real Browser E2E + Responsive Suite** against live FastAPI (`uvicorn`) + PostgreSQL + Redis + Vite dev server.
2. **Expanded Frontend Vitest Suite** covering all critical UI & error paths.
3. **Backend Security, Auth & Reliability Suite** testing every approval/execution edge case and invariant.
4. **PostgreSQL Scale Benchmark** (1,000 -> 5,000 -> 10,000 executions) measuring list endpoint latency and pagination.

