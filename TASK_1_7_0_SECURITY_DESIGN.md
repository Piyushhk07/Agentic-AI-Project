# Task 1.7.0 — Security & RBAC Design Specification

## 1. Threat Model
- **Primary Vulnerability Addressed:** Previously, `get_development_reviewer` (`backend/app/core/dependencies.py`) accepted an unauthenticated `X-Reviewer-Id` HTTP header, allowing any caller with network access to impersonate any reviewer and approve/execute/roll back simulator recovery actions.
- **Threats Mitigated:**
  - Header spoofing / reviewer impersonation (`X-Reviewer-Id` is ignored for identity).
  - Unauthenticated access to operational and recovery APIs.
  - Privilege escalation across roles (`VIEWER`, `OPERATOR`, `REVIEWER`, `ADMIN`).
  - Self-approval of recovery proposals (separation of duties: creator != approver).
  - Refresh token theft/replay (SHA-256 hashed tokens stored in `refresh_sessions`, rotation + reuse detection revoking token family).
  - Weak password storage (Argon2id with per-user random salt via `argon2-cffi`).
  - Permissive CORS (`allow_methods=["*"]`, `allow_headers=["*"]` replaced with explicit allowlists).

## 2. Authentication Architecture
- **Login (`POST /api/v1/auth/login`):** Validates email (case-insensitive) + Argon2id password hash, rejects `disabled`/`locked` accounts with generic `401` ("Invalid email or password"), issues short-lived Access JWT (`15 min` default) in JSON body and opaque Refresh Token (`7 days` default) in `HttpOnly`, `SameSite=Lax` cookie (`Secure` configurable via `AUTH_COOKIE_SECURE`). Rate-limited per IP/email.
- **Refresh (`POST /api/v1/auth/refresh`):** Reads refresh cookie (or JSON fallback for non-browser clients), looks up SHA-256 hash in `refresh_sessions`. If `is_revoked=True`, revokes the entire `family_id` (reuse detection) and returns `401`. Otherwise rotates: marks old session `is_revoked=True`, creates new session in same `family_id`, sets new cookie, returns fresh Access JWT.
- **Logout (`POST /api/v1/auth/logout`):** Revokes current refresh session in DB and clears cookie.
- **Current User (`GET /api/v1/auth/me`):** Returns authenticated `UserResponse` (never password hash or refresh token).

## 3. JWT Token Lifecycle & Key Rotation
- Claims: `sub` (`user_id` UUID), `email`, `role`, `type` (`"access"`), `iss` (`settings.jwt_issuer`), `aud` (`settings.jwt_audience`), `iat`, `exp`, `jti`.
- Explicit algorithm allowlist: `[settings.jwt_algorithm]` (default `HS256`).
- **Key Rotation:** Rotate `SECRET_KEY` via environment variable; short `15m` access TTL limits exposure window, and `refresh_sessions` can be revoked globally in PostgreSQL if a signing key is compromised.

## 4. Role-Permission Matrix (RBAC)
| Permission | VIEWER | OPERATOR | REVIEWER | ADMIN |
|---|---|---|---|---|
| `executions.read` | Yes | Yes | Yes | Yes |
| `executions.simulate` | No | Yes | No | Yes |
| `predictions.read` | Yes | Yes | Yes | Yes |
| `rca.read` | Yes | Yes | Yes | Yes |
| `rca.trigger` | No | Yes | No | Yes |
| `recovery.proposals.create` | No | Yes | No | Yes |
| `recovery.proposals.approve` | No | No | Yes | Yes |
| `recovery.proposals.reject` | No | No | Yes | Yes |
| `recovery.execute` | No | Yes | No | Yes |
| `recovery.rollback` | No | No | Yes | Yes |
| `recovery.reconcile` | No | Yes | No | Yes |
| `ledger.read` | Yes | Yes | Yes | Yes |
| `audit.read` | No | No | Yes | Yes |
| `users.manage` | No | No | No | Yes |
| `system.configure` | No | No | No | Yes |

*Note on Rollback Execution:* `APPROVE_ROLLBACK` requires `recovery.rollback` (`REVIEWER`/`ADMIN`); `ROLLBACK` execution and `RECONCILE` require `recovery.execute` / `recovery.rollback` (`ADMIN`, or `REVIEWER` for rollback approval + `OPERATOR`/`ADMIN` for execution). Let's grant `recovery.rollback` to `REVIEWER` and `ADMIN` (for `approve-rollback` and `rollback` if authorized) — or `approve-rollback` requires `recovery.rollback` (`REVIEWER`/`ADMIN`) and `rollback` requires `recovery.execute` or `recovery.rollback` (`ADMIN`/`REVIEWER`/`OPERATOR`? Per Phase 5: REVIEWER approves rollback, OPERATOR executes recovery, ADMIN does both; let's allow `recovery.rollback` on `REVIEWER` + `ADMIN` for `approve-rollback` and `recovery.rollback` or `recovery.execute` for `rollback`—actually granting `recovery.rollback` to `REVIEWER` and `ADMIN` and `recovery.execute` to `OPERATOR` and `ADMIN` matches Phase 5!).

## 5. Database Changes (`009_users_and_refresh_sessions`)
- `users`: `user_id` (UUID PK), `email` (unique lower index), `password_hash`, `display_name`, `role`, `account_status` (`active`, `disabled`, `locked`), `created_at`, `updated_at`, `last_login_at`.
- `refresh_sessions`: `session_id` (UUID PK), `user_id` (FK `users.user_id`), `token_hash` (unique), `family_id` (UUID indexed), `is_revoked`, `replaced_by_session_id`, `expires_at`, `created_at`, `revoked_at`.
- `recovery_proposals.created_by_user_id` (nullable UUID FK `users.user_id`) for separation-of-duties (preventing self-approval when creator is known).

## 6. Frontend & CORS Changes
- Access token stored in React memory only; refresh token in `HttpOnly` cookie (`credentials: 'include'`); single-flight refresh lock prevents concurrent duplicate `/auth/refresh` calls.
- Explicit CORS methods (`GET, POST, PATCH, OPTIONS`) and headers (`Authorization, Content-Type`).

