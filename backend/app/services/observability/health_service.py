"""Infrastructure Health Check Service.

Performs live connectivity probes against PostgreSQL and Redis with tight timeouts
so that a failing dependency is detected without blocking the event loop.
Returns typed, structured health states (HEALTHY / DEGRADED / UNHEALTHY).

Complies with AGENTS.md Architecture Rule #1, Rule #3, Section 3.4 (async),
and Section 8.1 (no secrets in logs or responses).
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import UTC, datetime

import redis.asyncio as aioredis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.schemas.observability_schemas import (
    ComponentHealthResponse,
    HealthStatus,
    InfrastructureHealthResponse,
)

logger = logging.getLogger(__name__)

# Maximum probe duration before marking a component DEGRADED / UNHEALTHY
_PROBE_TIMEOUT_S = 3.0


class HealthService:
    """Performs and aggregates live infrastructure health checks."""

    # ------------------------------------------------------------------
    # Individual component probes
    # ------------------------------------------------------------------

    @staticmethod
    async def check_postgres(db: AsyncSession | None) -> ComponentHealthResponse:
        """Probe PostgreSQL by executing a lightweight SELECT 1.

        Args:
            db: Async database session.  If None, the component is UNHEALTHY.

        Returns:
            ComponentHealthResponse with round-trip latency.
        """
        name = "postgresql"
        now = datetime.now(UTC)

        if db is None:
            return ComponentHealthResponse(
                name=name,
                status="UNHEALTHY",
                response_time_ms=None,
                detail="Database session unavailable — engine not initialised",
                checked_at=now,
            )

        try:
            start = time.monotonic()
            await asyncio.wait_for(
                db.execute(text("SELECT 1")),
                timeout=_PROBE_TIMEOUT_S,
            )
            rtt_ms = round((time.monotonic() - start) * 1000, 2)
            status: HealthStatus = "HEALTHY" if rtt_ms < 500 else "DEGRADED"
            detail = f"SELECT 1 succeeded in {rtt_ms} ms"
        except TimeoutError:
            rtt_ms = round(_PROBE_TIMEOUT_S * 1000, 2)
            status = "UNHEALTHY"
            detail = f"Probe timed out after {_PROBE_TIMEOUT_S}s"
        except Exception as exc:
            rtt_ms = None  # type: ignore[assignment]
            status = "UNHEALTHY"
            detail = f"Connection error: {type(exc).__name__}"
            logger.warning("PostgreSQL health probe failed: %s", exc)

        return ComponentHealthResponse(
            name=name,
            status=status,
            response_time_ms=rtt_ms,
            detail=detail,
            checked_at=datetime.now(UTC),
        )

    @staticmethod
    async def check_redis() -> ComponentHealthResponse:
        """Probe Redis by issuing a PING command.

        Returns:
            ComponentHealthResponse with round-trip latency.
        """
        name = "redis"

        try:
            client: aioredis.Redis = aioredis.from_url(
                settings.redis_url,
                decode_responses=True,
                socket_connect_timeout=_PROBE_TIMEOUT_S,
                socket_timeout=_PROBE_TIMEOUT_S,
            )
            start = time.monotonic()
            pong = await asyncio.wait_for(client.ping(), timeout=_PROBE_TIMEOUT_S)
            rtt_ms = round((time.monotonic() - start) * 1000, 2)
            await client.aclose()

            if pong:
                status: HealthStatus = "HEALTHY" if rtt_ms < 100 else "DEGRADED"
                detail = f"PING succeeded in {rtt_ms} ms"
            else:
                status = "DEGRADED"
                detail = "PING returned unexpected response"
        except TimeoutError:
            rtt_ms = round(_PROBE_TIMEOUT_S * 1000, 2)
            status = "UNHEALTHY"
            detail = f"Probe timed out after {_PROBE_TIMEOUT_S}s"
        except Exception as exc:
            rtt_ms = None  # type: ignore[assignment]
            status = "UNHEALTHY"
            detail = f"Connection error: {type(exc).__name__}"
            logger.warning("Redis health probe failed: %s", exc)

        return ComponentHealthResponse(
            name=name,
            status=status,
            response_time_ms=rtt_ms if rtt_ms is not None else None,
            detail=detail,
            checked_at=datetime.now(UTC),
        )

    @staticmethod
    async def check_redis_stream() -> ComponentHealthResponse:
        """Probe Redis Streams consumer group health by inspecting XINFO GROUPS.

        Returns:
            ComponentHealthResponse indicating whether the consumer group exists and is active.
        """
        name = "redis_streams"

        try:
            client: aioredis.Redis = aioredis.from_url(
                settings.redis_url,
                decode_responses=True,
                socket_connect_timeout=_PROBE_TIMEOUT_S,
                socket_timeout=_PROBE_TIMEOUT_S,
            )
            start = time.monotonic()
            groups = await asyncio.wait_for(
                client.xinfo_groups(settings.redis_stream_key),
                timeout=_PROBE_TIMEOUT_S,
            )
            rtt_ms = round((time.monotonic() - start) * 1000, 2)
            await client.aclose()

            group_exists = any(
                g.get("name") == settings.redis_stream_group for g in (groups or [])
            )
            if group_exists:
                status: HealthStatus = "HEALTHY"
                detail = f"Consumer group '{settings.redis_stream_group}' active"
            else:
                status = "DEGRADED"
                detail = f"Consumer group '{settings.redis_stream_group}' not yet created"
        except Exception as exc:
            rtt_ms = None  # type: ignore[assignment]
            status = "UNHEALTHY"
            detail = f"Stream probe error: {type(exc).__name__}"
            logger.warning("Redis Streams health probe failed: %s", exc)

        return ComponentHealthResponse(
            name=name,
            status=status,
            response_time_ms=rtt_ms if rtt_ms is not None else None,
            detail=detail,
            checked_at=datetime.now(UTC),
        )

    # ------------------------------------------------------------------
    # Aggregate health check
    # ------------------------------------------------------------------

    @staticmethod
    async def get_infrastructure_health(
        db: AsyncSession | None,
    ) -> InfrastructureHealthResponse:
        """Run all infrastructure probes concurrently and aggregate into an overall status.

        Args:
            db: Async database session for the PostgreSQL probe.

        Returns:
            InfrastructureHealthResponse with per-component and overall status.
        """
        pg_check, redis_check, stream_check = await asyncio.gather(
            HealthService.check_postgres(db),
            HealthService.check_redis(),
            HealthService.check_redis_stream(),
        )

        components = [pg_check, redis_check, stream_check]
        statuses = {c.status for c in components}

        if "UNHEALTHY" in statuses:
            overall: HealthStatus = "UNHEALTHY"
        elif "DEGRADED" in statuses:
            overall = "DEGRADED"
        else:
            overall = "HEALTHY"

        return InfrastructureHealthResponse(
            overall_status=overall,
            components=components,
            checked_at=datetime.now(UTC),
        )

