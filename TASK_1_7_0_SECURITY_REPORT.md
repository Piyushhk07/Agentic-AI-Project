# Task 1.7.0 — Production Authentication, RBAC & Security Report

## 1. Security Architecture
Replaced development-only `X-Reviewer-Id` header trust with Argon2id password hashing, JWT Bearer access tokens (`15 min` default), `HttpOnly` / `SameSite=Lax` refresh cookies backed by SHA-256 hashed `refresh_sessions` with token-family reuse detection, and centralized RBAC (`require_permission`).

## 2. Authentication Flow & 3. Token Lifecycle
- `POST /api/v1/auth/login`: Verifies email (case-insensitive) + Argon2id hash, checks `account_status == 'active'`, rate-limits attempts, issues Access JWT (`sub`, `email`, `role`, `type="access"`, `iss`, `aud`, `exp`, `jti`) + opaque Refresh Token in `HttpOnly` cookie.
- `POST /api/v1/auth/refresh`: Rotates refresh token atomically (`FOR UPDATE`), revokes prior session, and revokes the entire `family_id` if a revoked token is replayed.
- `POST /api/v1/auth/logout`: Revokes active refresh session and clears cookie.
- `GET /api/v1/auth/me`: Returns authenticated `UserResponse` and effective permissions.

## 4. Role-Permission Matrix
Defined in `backend/app/core/rbac.py` for `VIEWER`, `OPERATOR`, `REVIEWER`, and `ADMIN` across 15 explicit permissions (`executions.read`, `executions.simulate`, `predictions.read`, `rca.read`, `rca.trigger`, `recovery.proposals.create`, `recovery.proposals.approve`, `recovery.proposals.reject`, `recovery.execute`, `recovery.rollback`, `recovery.reconcile`, `ledger.read`, `audit.read`, `users.manage`, `system.configure`).

## 5. User Management
- Admin-only `GET /api/v1/users`, `POST /api/v1/users`, `PATCH /api/v1/users/{id}/role`, `PATCH /api/v1/users/{id}/status` (`users.manage`).
- Prevents admin self-demotion and self-disablement; revokes active refresh sessions on disable/lock.
- Bootstrap procedure: `.\.venv\Scripts\python.exe scripts/bootstrap_admin.py`.

## 6. Recovery Approval Identity Hardening & Separation of Duties
- `get_development_reviewer` removed; `X-Reviewer-Id` is never trusted.
- `RecoveryProposal.created_by_user_id` tracks creator; `approve_proposal()` blocks self-approval (`403 Forbidden`).

## 7. Audit Actor Attribution
- Extended `audit_log` constraints (`010_audit_log_auth_actions`) for `login_success`, `login_failure`, `logout`, `refresh_rotated`, `refresh_reuse_detected`, `user_created`, `role_changed`, `account_status_changed`, and `authorization_denied`.

## 8. CORS Changes
- Replaced `allow_methods=["*"]` and `allow_headers=["*"]` in `backend/app/main.py` with explicit `settings.cors_allow_methods` and `settings.cors_allow_headers`.

## 9. Database Migrations
- `009_users_and_refresh_sessions`: `users`, `refresh_sessions`, `recovery_proposals.created_by_user_id`.
- `010_audit_log_auth_actions`: updated `audit_log` check constraints.

## 10–12. Test Results
See final verification output for exact backend, frontend Vitest, and Playwright E2E counts.

## 13. Known Limitations & 14. Remaining Production Blockers
- Password reset / email verification flows are not implemented in this milestone.
- `AUTH_COOKIE_SECURE` defaults to `false` for local HTTP `localhost` development; must be `true` behind HTTPS in production.
- In-memory login rate limiter (`_LOGIN_ATTEMPTS`) is per-process; multi-replica production deployments should back it with Redis.
- Recovery execution remains simulator-only (`recovery_execution_enabled = False`, `autonomous_execution_enabled = False`).

