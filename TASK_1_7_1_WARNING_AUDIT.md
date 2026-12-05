# Task 1.7.1 — Backend Warning Audit

## 1. Original Warning Baseline (Task 1.7.0)
- **Total Warnings:** `143` across `240` backend tests.

## 2. Warning Categories & Root Causes

| Category | Source | Count | Root Cause | Fix / Disposition |
|---|---|---|---|---|
| Third-party Deprecation | `jose/jwt.py:311` (`python-jose==3.3.0`) | ~136 | `python-jose` internally calls `datetime.utcnow()` when validating `exp`/`nbf` claims in `jwt.decode()`. Our `create_access_token()` already uses `datetime.now(UTC)`. | Documented third-party dependency behavior; requires replacing `python-jose` with `PyJWT` in a future dependency upgrade. Not suppressed globally. |
| Test Client Deprecation | `httpx/_client.py:1559` (`test_task_1_7_0_auth_and_rbac.py`) | 5 | Per-request `cookies={...}` argument to `client.post(...)` is deprecated in `httpx`. | **Fixed:** Migrated to `client.cookies.set(...)` on the `AsyncClient` instance (0 remaining). |
| AsyncMock RuntimeWarning | `test_health_service.py` (`TestCheckRedis`, `TestCheckRedisStream`) | 2 | Mocking `asyncio.wait_for` with `side_effect=TimeoutError()` leaves `mock_client.ping()` coroutine unawaited during GC. | Pre-existing unit mock behavior; documented without blanket warning filters. |

## 3. Compatibility & Verification Notes
- No global `filterwarnings` suppressions were added to `pyproject.toml`.
- All 5 warnings newly introduced by Task 1.7.0 (`httpx` per-request cookies) were eliminated cleanly.
- Remaining warnings are strictly third-party `python-jose` `datetime.utcnow()` calls and pre-existing `AsyncMock` timeout test mocks.

