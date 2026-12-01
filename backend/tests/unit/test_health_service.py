"""Unit tests for HealthService.

All external dependencies (AsyncSession, Redis client) are mocked.
Tests verify HEALTHY / DEGRADED / UNHEALTHY transitions for each probe
and correct aggregation in get_infrastructure_health().

Mock strategy:
- PostgreSQL: use AsyncMock for the session (db.execute must be awaitable).
- Redis client: use MagicMock as the outer client and explicitly assign AsyncMock
  only to the specific methods that the production code awaits (ping, aclose,
  xinfo_groups). Using a plain AsyncMock for the whole client causes
  AsyncMock to create phantom coroutines for every attribute access, producing
  "coroutine was never awaited" RuntimeWarnings even when the test passes.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def _make_redis_client(**async_methods: list) -> MagicMock:
    """Return a MagicMock Redis client with specified methods as AsyncMock.

    Args:
        **async_methods: keyword args where the key is a method name and
            the value is passed as return_value or side_effect to AsyncMock.

    Returns:
        MagicMock configured with async methods.
    """
    client = MagicMock()
    for method_name, return_value in async_methods.items():
        if isinstance(return_value, Exception):
            setattr(client, method_name, AsyncMock(side_effect=return_value))
        else:
            setattr(client, method_name, AsyncMock(return_value=return_value))
    # aclose is always needed as an awaitable no-op
    if "aclose" not in async_methods:
        client.aclose = AsyncMock(return_value=None)
    return client


# ---------------------------------------------------------------------------
# PostgreSQL probe
# ---------------------------------------------------------------------------


class TestCheckPostgres:
    """Tests for HealthService.check_postgres()."""

    @pytest.mark.asyncio
    async def test_healthy_db_returns_healthy_status(self) -> None:
        """Fast SELECT 1 → HEALTHY."""
        from app.services.observability.health_service import HealthService

        db = AsyncMock()
        db.execute.return_value = MagicMock()

        result = await HealthService.check_postgres(db)

        assert result.name == "postgresql"
        assert result.status == "HEALTHY"
        assert result.response_time_ms is not None
        assert result.response_time_ms >= 0.0

    @pytest.mark.asyncio
    async def test_none_db_returns_unhealthy(self) -> None:
        """db=None → UNHEALTHY without attempting a query."""
        from app.services.observability.health_service import HealthService

        result = await HealthService.check_postgres(None)

        assert result.status == "UNHEALTHY"
        assert result.response_time_ms is None

    @pytest.mark.asyncio
    async def test_timeout_returns_unhealthy(self) -> None:
        """asyncio.TimeoutError → UNHEALTHY.

        Patches wait_for at the health_service module level so the patch
        intercepts before db.execute() creates any internal AsyncMock coroutine.
        """
        from app.services.observability.health_service import HealthService

        db = AsyncMock()

        with patch(
            "app.services.observability.health_service.asyncio.wait_for",
            side_effect=TimeoutError(),
        ):
            result = await HealthService.check_postgres(db)

        assert result.status == "UNHEALTHY"

    @pytest.mark.asyncio
    async def test_generic_exception_returns_unhealthy(self) -> None:
        """Any exception during SELECT 1 → UNHEALTHY.

        Uses a MagicMock session (not AsyncMock) to avoid creating an
        AsyncMock coroutine for db.execute() that would be garbage-collected
        unawaited when asyncio.wait_for raises before the coroutine is consumed.
        The production code path is: asyncio.wait_for(db.execute(...), ...) —
        patching wait_for to raise means db.execute() is called but its return
        value (a plain MagicMock, not a coroutine) is discarded safely.
        """
        from app.services.observability.health_service import HealthService

        db = MagicMock()

        with patch(
            "app.services.observability.health_service.asyncio.wait_for",
            side_effect=OSError("Connection refused"),
        ):
            result = await HealthService.check_postgres(db)

        assert result.status == "UNHEALTHY"
        assert "Connection refused" in (result.detail or "") or "OSError" in (result.detail or "")


# ---------------------------------------------------------------------------
# Redis PING probe
# ---------------------------------------------------------------------------


class TestCheckRedis:
    """Tests for HealthService.check_redis()."""

    @pytest.mark.asyncio
    async def test_fast_ping_returns_healthy(self) -> None:
        """PING succeeds quickly → HEALTHY or DEGRADED depending on RTT."""
        from app.services.observability.health_service import HealthService

        mock_client = _make_redis_client(ping=True)

        with patch("redis.asyncio.from_url", return_value=mock_client):
            result = await HealthService.check_redis()

        assert result.name == "redis"
        assert result.status in ("HEALTHY", "DEGRADED")
        assert result.response_time_ms is not None

    @pytest.mark.asyncio
    async def test_connection_error_returns_unhealthy(self) -> None:
        """OSError on PING → UNHEALTHY."""
        from app.services.observability.health_service import HealthService

        mock_client = _make_redis_client(ping=OSError("Connection refused"))

        with patch("redis.asyncio.from_url", return_value=mock_client):
            result = await HealthService.check_redis()

        assert result.status == "UNHEALTHY"

    @pytest.mark.asyncio
    async def test_timeout_returns_unhealthy(self) -> None:
        """asyncio.TimeoutError on PING → UNHEALTHY."""
        from app.services.observability.health_service import HealthService

        mock_client = _make_redis_client(ping=True)

        with patch("redis.asyncio.from_url", return_value=mock_client), \
             patch(
                 "app.services.observability.health_service.asyncio.wait_for",
                 side_effect=TimeoutError(),
             ):
            result = await HealthService.check_redis()

        assert result.status == "UNHEALTHY"


# ---------------------------------------------------------------------------
# Redis Streams consumer group probe
# ---------------------------------------------------------------------------


class TestCheckRedisStream:
    """Tests for HealthService.check_redis_stream()."""

    @pytest.mark.asyncio
    async def test_consumer_group_exists_returns_healthy(self) -> None:
        """XINFO GROUPS returns group → HEALTHY."""
        from app.core.config import settings
        from app.services.observability.health_service import HealthService

        groups = [{"name": settings.redis_stream_group}]
        mock_client = _make_redis_client(xinfo_groups=groups)

        with patch("redis.asyncio.from_url", return_value=mock_client):
            result = await HealthService.check_redis_stream()

        assert result.name == "redis_streams"
        assert result.status == "HEALTHY"

    @pytest.mark.asyncio
    async def test_consumer_group_missing_returns_degraded(self) -> None:
        """XINFO GROUPS returns different group name → DEGRADED."""
        from app.services.observability.health_service import HealthService

        mock_client = _make_redis_client(xinfo_groups=[{"name": "other_group"}])

        with patch("redis.asyncio.from_url", return_value=mock_client):
            result = await HealthService.check_redis_stream()

        assert result.status == "DEGRADED"

    @pytest.mark.asyncio
    async def test_empty_groups_returns_degraded(self) -> None:
        """XINFO GROUPS returns empty list → DEGRADED (group not yet created)."""
        from app.services.observability.health_service import HealthService

        mock_client = _make_redis_client(xinfo_groups=[])

        with patch("redis.asyncio.from_url", return_value=mock_client):
            result = await HealthService.check_redis_stream()

        assert result.status == "DEGRADED"

    @pytest.mark.asyncio
    async def test_xinfo_exception_returns_unhealthy(self) -> None:
        """Exception on XINFO GROUPS → UNHEALTHY."""
        from app.services.observability.health_service import HealthService

        mock_client = _make_redis_client(xinfo_groups=OSError("Stream not found"))

        with patch("redis.asyncio.from_url", return_value=mock_client):
            result = await HealthService.check_redis_stream()

        assert result.status == "UNHEALTHY"


# ---------------------------------------------------------------------------
# Aggregate infrastructure health
# ---------------------------------------------------------------------------


class TestGetInfrastructureHealth:
    """Tests for HealthService.get_infrastructure_health()."""

    @pytest.mark.asyncio
    async def test_all_healthy_returns_healthy_overall(self) -> None:
        """All components HEALTHY → overall HEALTHY."""
        from datetime import UTC, datetime

        from app.schemas.observability_schemas import ComponentHealthResponse
        from app.services.observability.health_service import HealthService

        def _comp(name: str, status: str) -> ComponentHealthResponse:
            return ComponentHealthResponse(
                name=name, status=status,  # type: ignore[arg-type]
                response_time_ms=5.0, detail="OK", checked_at=datetime.now(UTC),
            )

        # Use AsyncMock for patch.object so the staticmethod coroutines are properly
        # replaced — a bare return_value on a coroutine staticmethod can leave phantom
        # coroutines from asyncio.gather's internal tracking.
        with patch.object(HealthService, "check_postgres", AsyncMock(return_value=_comp("postgresql", "HEALTHY"))), \
             patch.object(HealthService, "check_redis", AsyncMock(return_value=_comp("redis", "HEALTHY"))), \
             patch.object(HealthService, "check_redis_stream", AsyncMock(return_value=_comp("redis_streams", "HEALTHY"))):
            result = await HealthService.get_infrastructure_health(db=MagicMock())

        assert result.overall_status == "HEALTHY"
        assert len(result.components) == 3

    @pytest.mark.asyncio
    async def test_one_unhealthy_returns_unhealthy_overall(self) -> None:
        """Any UNHEALTHY component → overall UNHEALTHY."""
        from datetime import UTC, datetime

        from app.schemas.observability_schemas import ComponentHealthResponse
        from app.services.observability.health_service import HealthService

        def _comp(name: str, status: str) -> ComponentHealthResponse:
            return ComponentHealthResponse(
                name=name, status=status,  # type: ignore[arg-type]
                response_time_ms=5.0, detail="x", checked_at=datetime.now(UTC),
            )

        with patch.object(HealthService, "check_postgres", AsyncMock(return_value=_comp("postgresql", "UNHEALTHY"))), \
             patch.object(HealthService, "check_redis", AsyncMock(return_value=_comp("redis", "HEALTHY"))), \
             patch.object(HealthService, "check_redis_stream", AsyncMock(return_value=_comp("redis_streams", "HEALTHY"))):
            result = await HealthService.get_infrastructure_health(db=MagicMock())

        assert result.overall_status == "UNHEALTHY"

    @pytest.mark.asyncio
    async def test_one_degraded_returns_degraded_overall(self) -> None:
        """HEALTHY + DEGRADED → overall DEGRADED (not UNHEALTHY)."""
        from datetime import UTC, datetime

        from app.schemas.observability_schemas import ComponentHealthResponse
        from app.services.observability.health_service import HealthService

        def _comp(name: str, status: str) -> ComponentHealthResponse:
            return ComponentHealthResponse(
                name=name, status=status,  # type: ignore[arg-type]
                response_time_ms=5.0, detail="x", checked_at=datetime.now(UTC),
            )

        with patch.object(HealthService, "check_postgres", AsyncMock(return_value=_comp("postgresql", "HEALTHY"))), \
             patch.object(HealthService, "check_redis", AsyncMock(return_value=_comp("redis", "DEGRADED"))), \
             patch.object(HealthService, "check_redis_stream", AsyncMock(return_value=_comp("redis_streams", "HEALTHY"))):
            result = await HealthService.get_infrastructure_health(db=MagicMock())

        assert result.overall_status == "DEGRADED"

    @pytest.mark.asyncio
    async def test_unhealthy_beats_degraded(self) -> None:
        """UNHEALTHY + DEGRADED → overall UNHEALTHY."""
        from datetime import UTC, datetime

        from app.schemas.observability_schemas import ComponentHealthResponse
        from app.services.observability.health_service import HealthService

        def _comp(name: str, status: str) -> ComponentHealthResponse:
            return ComponentHealthResponse(
                name=name, status=status,  # type: ignore[arg-type]
                response_time_ms=5.0, detail="x", checked_at=datetime.now(UTC),
            )

        with patch.object(HealthService, "check_postgres", AsyncMock(return_value=_comp("postgresql", "DEGRADED"))), \
             patch.object(HealthService, "check_redis", AsyncMock(return_value=_comp("redis", "UNHEALTHY"))), \
             patch.object(HealthService, "check_redis_stream", AsyncMock(return_value=_comp("redis_streams", "HEALTHY"))):
            result = await HealthService.get_infrastructure_health(db=MagicMock())

        assert result.overall_status == "UNHEALTHY"
