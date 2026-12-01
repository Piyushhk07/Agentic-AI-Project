"""Redis Streams Telemetry Producer.

Publishes structured telemetry events to the Redis stream buffer (telemetry:events)
with explicit JSON serialization, error handling, and memory backpressure detection.
Complies with AGENTS.md Section 3.4 (Async) and Architecture Rule #4.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

import redis.asyncio as aioredis
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import ResponseError

from app.core.config import settings
from app.core.exceptions import StreamBackpressureError, TelemetrySerializationError
from app.schemas.telemetry_schemas import TelemetryEventCreate

logger = logging.getLogger(__name__)


class StreamProducer:
    """Async publisher for writing telemetry event frames to Redis Streams."""

    def __init__(
        self,
        redis_client: aioredis.Redis | None = None,
        stream_key: str | None = None,
    ) -> None:
        """Initialize StreamProducer.

        Args:
            redis_client: Optional existing async Redis client instance.
            stream_key: Redis Streams key. Defaults to settings.redis_stream_key.
        """
        self._redis = redis_client
        self._stream_key = stream_key or settings.redis_stream_key
        self._owns_client = redis_client is None

    async def _get_client(self) -> aioredis.Redis:
        """Obtain or lazily instantiate the async Redis client."""
        if self._redis is None:
            self._redis = aioredis.from_url(
                settings.redis_url,
                decode_responses=True,
                encoding="utf-8",
            )
        return self._redis

    def _serialize_event_to_fields(self, event: TelemetryEventCreate) -> dict[str, str]:
        """Serialize a TelemetryEventCreate into flat string key-value pairs for XADD.

        Args:
            event: The Pydantic telemetry event schema.

        Returns:
            Dictionary of string fields ready for Redis stream persistence.
        """
        try:
            ts = event.created_at or datetime.now(UTC)
            event_dict: dict[str, Any] = {
                "event_id": str(event.event_id) if event.event_id else None,
                "execution_id": str(event.execution_id),
                "event_type": event.event_type,
                "severity": event.severity,
                "created_at": ts.isoformat(),
                "payload": event.payload,
            }
            raw_data = json.dumps(event_dict, default=str)
            return {
                "event_id": str(event.event_id or ""),
                "execution_id": str(event.execution_id),
                "event_type": event.event_type,
                "severity": event.severity,
                "data": raw_data,
            }
        except Exception as exc:
            raise TelemetrySerializationError(f"Failed to serialize event: {exc}") from exc

    async def publish_event(self, event: TelemetryEventCreate) -> str:
        """Publish a single telemetry event to the Redis stream.

        Args:
            event: The telemetry event to append to the stream.

        Returns:
            The Redis stream entry ID assigned by XADD.

        Raises:
            StreamBackpressureError: If Redis rejects command due to memory policy limits.
            RedisConnectionError: If connection to Redis fails.
        """
        client = await self._get_client()
        fields = self._serialize_event_to_fields(event)

        try:
            entry_id = await client.xadd(self._stream_key, fields)
            return entry_id
        except ResponseError as resp_err:
            if "OOM" in str(resp_err) or "maxmemory" in str(resp_err):
                logger.error("Redis stream buffer memory exhausted: %s", resp_err)
                raise StreamBackpressureError(
                    "Redis memory ceiling reached; telemetry event dropped under noeviction policy",
                    details={"stream_key": self._stream_key, "error": str(resp_err)},
                ) from resp_err
            raise
        except RedisConnectionError as conn_err:
            logger.error("Failed to connect to Redis stream at %s: %s", settings.redis_url, conn_err)
            raise

    async def publish_batch(self, events: list[TelemetryEventCreate]) -> list[str]:
        """Publish a list of telemetry events as a pipelined batch to Redis Streams.

        Args:
            events: List of telemetry event schemas to publish.

        Returns:
            List of Redis stream entry IDs.
        """
        if not events:
            return []

        client = await self._get_client()
        pipe = client.pipeline()

        for event in events:
            fields = self._serialize_event_to_fields(event)
            pipe.xadd(self._stream_key, fields)

        try:
            results = await pipe.execute()
            return [str(res) for res in results]
        except ResponseError as resp_err:
            if "OOM" in str(resp_err) or "maxmemory" in str(resp_err):
                logger.error("Pipeline batch failed due to Redis memory limits: %s", resp_err)
                raise StreamBackpressureError(
                    "Redis buffer capacity exceeded during batch publish",
                    details={"batch_size": len(events), "error": str(resp_err)},
                ) from resp_err
            raise

    async def get_stream_length(self) -> int:
        """Return the current length (number of unpruned entries) of the telemetry stream."""
        client = await self._get_client()
        try:
            return await client.xlen(self._stream_key)
        except Exception:
            return 0

    async def close(self) -> None:
        """Close connection if owned by this instance."""
        if self._owns_client and self._redis is not None:
            await self._redis.aclose()
            self._redis = None

