# Human-Approved Recovery Planning Guide (`Task 1.6.1`)

> **Scope:** Planning, Risk Evaluation, Human Approval, and Immutable Audit Trail **ONLY**.  
> **Safety Invariant:** Approved proposals are approval records only (`execution_triggered=false`, `autonomous_execution_enabled=false`). No remediation is executed.

---

## 1. Workflow & Lifecycle
1. An eligible RCA report (`completed`, `provisional`, or `inconclusive`) is submitted to `POST /api/v1/recovery/proposals`.
2. `select_strategy()` (`backend/app/services/recovery/strategy_catalogue.py`) deterministically selects a strategy from `STRATEGY_CATALOGUE` (and checks `FallbackRegistry` before recommending any alternative tool/endpoint).
3. `RiskEvaluator.evaluate()` (`backend/app/services/recovery/risk_evaluator.py`) computes a server-side `risk_score` (`0.0–1.0`), `risk_level` (`LOW`, `MEDIUM`, `HIGH`, `CRITICAL`), and `approval_requirement`.
4. `CRITICAL` proposals enter `proposal_status="blocked"` and cannot be approved. All other proposals enter `pending_approval`.
5. Transitions (`pending_approval → approved | rejected | cancelled | expired`) are row-locked (`SELECT ... FOR UPDATE`), version-checked (`proposal_version`), content-hash-verified (`content_hash`), and logged to `audit_log`.

## 2. Development Reviewer Authentication Limitation
Because a production `users` table / RBAC service is not yet implemented, `get_development_reviewer()` accepts either a signed JWT Bearer token (`decode_access_token`) or an explicit `X-Reviewer-Id` header (rejecting missing or `anonymous` actors). Production identity/RBAC integration is required before production deployment.

## 3. Verification Commands (Windows `.venv`)
- **Migrations:** `Push-Location backend; ..\.venv\Scripts\alembic.exe upgrade head; Pop-Location`
- **Focused Tests:** `.\.venv\Scripts\python.exe -m pytest backend/tests/unit/test_recovery_planning.py backend/tests/integration/test_recovery_planning_api.py -v --tb=short`
- **Full Suite:** `.\.venv\Scripts\python.exe -m pytest backend/tests -v --tb=short`

