# Task 1.7.1 — Authentication Reliability & Security Hardening Report

## 1. Warning Audit Summary
- **Baseline (Task 1.7.0):** `143` warnings across `240` backend tests.
- **Fixes Applied:**
  - Eliminated all `5` `httpx` per-request `cookies={...}` deprecation warnings in `backend/tests/integration/test_task_1_7_0_auth_and_rbac.py` by migrating to `client.cookies.set(settings.auth_cookie_name, ...)`.
  - No global `filterwarnings` suppressions were added to `pyproject.toml`.
- **Current Result (Task 1.7.1):** `243 passed, 143 warnings` (`+3` new hardening tests).
  - `141` warnings are third-party `DeprecationWarning: datetime.datetime.utcnow()` inside `jose/jwt.py:311` (`python-jose==3.3.0`) during `jwt.decode()`. Our own `create_access_token()` already uses `datetime.now(UTC)`.
  - `2` warnings are pre-existing `AsyncMock` timeout mock `RuntimeWarning`s in `backend/tests/unit/test_health_service.py` (`TestCheckRedisStream`).
  - Full audit details are documented in [TASK_1_7_1_WARNING_AUDIT.md](file:///C:/Users/piyus/Downloads/rag%20project/TASK_1_7_1_WARNING_AUDIT.md).

## 2. Redis-Backed Distributed Login Rate Limiter
- **Implementation:** `backend/app/services/auth/auth_service.py` replaced the process-local `_LOGIN_ATTEMPTS` store with an atomic Redis Lua-script rate limiter (`_RATE_LIMIT_LUA`) using `INCR` + `PEXPIRE` on first increment.
- **Key Privacy & Normalization:** Emails are normalized (`strip().lower()`) and hashed with SHA-256 (`auth:rl:acct:<sha256>` and `auth:rl:ip:<sha256>`); no plaintext emails or raw IPs are stored in Redis keys.
- **429 & Audit Logging:** Exceeding the limit returns HTTP `429 Too Many Requests` with an explicit `Retry-After` header and writes an `auth_rate_limited` audit event to `audit_logs` without leaking credentials.
- **Redis Outage Policy:** Controlled by `auth_rate_limit_fail_closed` in `Settings`:
  - `True`: returns HTTP `503 Service Unavailable` (`Authentication rate limiter unavailable`).
  - `False`: falls back to a bounded per-process window (`min(limit, 3)`) rather than failing open without limits.

## 3. Cookie & Deployment Configuration Hardening
- **`backend/app/core/config.py`:**
  - Added `auth_cookie_domain: str | None = None`, `auth_cookie_path: str = "/api/v1/auth"`, and `auth_rate_limit_fail_closed: bool = False`.
  - Added `Settings.validate_security_configuration()` invoked at startup in `backend/app/main.py` (`lifespan()`), which rejects production startups with default/short `secret_key` (`<32` chars), `auth_cookie_secure=False`, `auth_cookie_samesite="none"` without `auth_cookie_secure=True`, wildcard/localhost `allowed_origins`, or `auth_rate_limit_fail_closed=False`.
- **`backend/app/api/auth.py`:** `_set_refresh_cookie()` and `logout()` apply consistent `httponly=True`, `secure`, `samesite`, `path`, and `domain` attributes.
- **`.env.example`:** Updated with `AUTH_COOKIE_PATH=/api/v1/auth`, `AUTH_COOKIE_DOMAIN`, `AUTH_RATE_LIMIT_FAIL_CLOSED=false`, and production deployment notes.

## 4. CSRF Protection on Cookie Endpoints
- **`backend/app/api/auth.py`:** Added `_validate_cookie_csrf(request)` on `POST /api/v1/auth/refresh` and `POST /api/v1/auth/logout`:
  - Rejects `Sec-Fetch-Site: cross-site` with HTTP `403`.
  - Validates `Origin` (or `Referer` origin fallback) against `settings.allowed_origins` when present, rejecting untrusted origins with HTTP `403`.

## 5. JWT, Refresh-Session, and User Lifecycle Hardening
- Verified in `backend/tests/integration/test_task_1_7_1_auth_hardening.py`:
  - Strict JWT `type`, `iss`, and `aud` validation rejects refresh tokens used as access tokens and tokens with mismatched issuer/audience claims.
  - Account disablement immediately rejects active access JWTs on protected endpoints, revokes refresh sessions, and blocks subsequent refreshes.
  - Role downgrade takes effect immediately on subsequent requests via live DB role lookup.
- **Frontend Single-Flight Refresh Fix:** `frontend/src/api/dashboard.ts` (`dashboardApi.refreshSession()`) now coalesces concurrent calls via `refreshSessionInFlight` so React 18 `<StrictMode>` mount/remount cycles in development do not issue duplicate `POST /api/v1/auth/refresh` requests that would trigger refresh-token reuse detection.

## 6. Auth Health Endpoint
- **`GET /api/v1/auth/health`** (`backend/app/api/auth.py`, `AuthService.get_auth_health()`, `AuthHealthResponse` in `backend/app/schemas/auth_schemas.py`):
  - Returns non-sensitive readiness fields: `status`, `auth_mode`, `database_healthy`, `redis_rate_limiter_healthy`, `rate_limit_fail_closed`, `cookie_secure`, and `cookie_samesite`.

## 7. Safety & Architecture Invariants Preserved
- `recovery_execution_enabled = False`, `dry_run_enabled = True`, `autonomous_execution_enabled = False` remain unchanged in `Settings`.
- `X-Reviewer-Id` header trust remains completely removed.
- Alembic schema remains at `010_audit_log_auth_actions (head)`.

## 8. Verification Results
- **Backend Ruff:** `.\.venv\Scripts\ruff.exe check backend/app` and `backend/tests/integration/test_task_1_7_1_auth_hardening.py` + `test_task_1_7_0_auth_and_rbac.py` — `All checks passed!`.
- **Backend Pytest:** `.\.venv\Scripts\python.exe -m pytest backend/tests -v --tb=short` — `243 passed, 143 warnings` in `226.05s`.
- **Frontend Lint & Build:** `npm run lint` (`eslint src`) and `npm run build` (`tsc -b && vite build`) — passed.
- **Frontend Vitest:** `npm test` — `6 passed (6)` in `Dashboard.test.tsx` (including concurrent 401 single-flight refresh and session-expired redirect tests).
- **Playwright E2E:** `npx playwright test` — `7 passed (54.4s)` (including real-browser session persistence across `page.reload()` and logout session clearing).
