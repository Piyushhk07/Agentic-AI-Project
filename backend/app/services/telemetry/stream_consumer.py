"""Redis Streams Telemetry Consumer Group Worker.

Reads batches of telemetry events from Redis Streams, persists them to PostgreSQL
via TelemetryIngestionService, and acknowledges messages only after database commit.
Includes pending message recovery for unacknowledged/orphaned events.
Complies with AGENTS.md Section 3.4 (Async), Rule #1, and Reliability commitments.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime
from typing import Any

import redis.asyncio as aioredis
from redis.exceptions import ResponseError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.schemas.telemetry_schemas import PipelineStatusResponse, TelemetryEventCreate
from app.services.telemetry.ingestion_service import TelemetryIngestionService

logger = logging.getLogger(__name__)


class StreamConsumer:
    """Async Redis Streams consumer group worker with reliable ACK and recovery."""

    def __init__(
        self,
        redis_client: aioredis.Redis | None = None,
        stream_key: str | None = None,
        group_name: str | None = None,
        consumer_id: str | None = None,
    ) -> None:
        """Initialize StreamConsumer.

        Args:
            redis_client: Optional existing async Redis client.
            stream_key: Redis Streams key to consume from.
            group_name: Consumer group name.
            consumer_id: Unique consumer identifier within the group.
        """
        self._redis = redis_client
        self._stream_key = stream_key or settings.redis_stream_key
        self._group_name = group_name or settings.redis_stream_group
        self._consumer_id = consumer_id or f"worker-{uuid.uuid4().hex[:8]}"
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

    async def ensure_consumer_group(self) -> bool:
        """Ensure that the consumer group exists on the stream.

        Returns:
            True if created or already exists, False on fatal error.
        """
        client = await self._get_client()
        try:
            await client.xgroup_create(
                name=self._stream_key,
                groupname=self._group_name,
                id="0",
                mkstream=True,
            )
            logger.info("Created Redis Streams consumer group: '%s' on '%s'", self._group_name, self._stream_key)
            return True
        except ResponseError as err:
            if "BUSYGROUP" in str(err):
                # Group already exists
                return True
            logger.error("Failed to create consumer group '%s': %s", self._group_name, err)
            raise

    def _parse_message_to_event(self, msg_id: str, fields: dict[str, Any]) -> TelemetryEventCreate | None:
        """Parse raw stream entry fields into a validated TelemetryEventCreate schema.

        Args:
            msg_id: Stream message ID.
            fields: Stream entry key-value mapping.

        Returns:
            TelemetryEventCreate if valid, None if parsing failed.
        """
        try:
            if "data" in fields:
                raw_json = fields["data"]
                data_dict = json.loads(raw_json)
                created_at_val = data_dict.get("created_at")
                if isinstance(created_at_val, str):
                    created_at_dt = datetime.fromisoformat(created_at_val)
                else:
                    created_at_dt = None

                ev_id = uuid.UUID(data_dict["event_id"]) if data_dict.get("event_id") else uuid.uuid4()
                exec_id = uuid.UUID(data_dict["execution_id"])

                return TelemetryEventCreate(
                    event_id=ev_id,
                    execution_id=exec_id,
                    event_type=data_dict["event_type"],
                    severity=data_dict.get("severity", "info"),
                    created_at=created_at_dt,
                    payload=data_dict.get("payload", {}),
                )
            else:
                # Fallback to direct field values
                ev_id = uuid.UUID(fields["event_id"]) if fields.get("event_id") else uuid.uuid4()
                exec_id = uuid.UUID(fields["execution_id"])
                raw_payload = fields.get("payload", "{}")
                payload = json.loads(raw_payload) if isinstance(raw_payload, str) else raw_payload

                return TelemetryEventCreate(
                    event_id=ev_id,
                    execution_id=exec_id,
                    event_type=fields.get("event_type", "step_start"),
                    severity=fields.get("severity", "info"),
                    created_at=datetime.fromisoformat(fields["created_at"]) if "created_at" in fields else None,
                    payload=payload,
                )
        except Exception as exc:
            logger.warning("Skipping corrupted stream message %s: %s", msg_id, exc)
            return None

    async def consume_batch(
        self,
        db: AsyncSession,
        count: int = 50,
        block_ms: int = 1000,
    ) -> int:
        """Read a batch of messages from the stream, persist to DB, and XACK on success.

        Args:
            db: Async database session for persistence.
            count: Maximum entries to read in this batch.
            block_ms: Milliseconds to block waiting for new messages (0 for non-blocking).

        Returns:
            Count of messages successfully persisted and acknowledged.
        """
        await self.ensure_consumer_group()
        client = await self._get_client()

        # Read unread messages targeted to this consumer group (using '>')
        try:
            streams_response = await client.xreadgroup(
                groupname=self._group_name,
                consumername=self._consumer_id,
                streams={self._stream_key: ">"},
                count=count,
                block=block_ms if block_ms > 0 else None,
            )
        except Exception as err:
            logger.error("Error reading from Redis Streams: %s", err)
            return 0

        if not streams_response:
            return 0

        messages_to_ack: list[str] = []
        events_to_persist: list[TelemetryEventCreate] = []

        for _stream, msg_list in streams_response:
            for msg_id, fields in msg_list:
                event = self._parse_message_to_event(msg_id, fields)
                if event is not None:
                    events_to_persist.append(event)
                    messages_to_ack.append(msg_id)
                else:
                    # Message is malformed; ack it so it does not block the group permanently
                    messages_to_ack.append(msg_id)

        if not events_to_persist:
            if messages_to_ack:
                await client.xack(self._stream_key, self._group_name, *messages_to_ack)
            return 0

        # Persist to PostgreSQL first
        try:
            persisted_count = await TelemetryIngestionService.persist_events_batch(events_to_persist, db)
        except Exception as db_err:
            logger.error("DB persistence failed for stream batch; refusing to XACK: %s", db_err)
            raise

        # ACK only after successful DB commit
        if messages_to_ack:
            await client.xack(self._stream_key, self._group_name, *messages_to_ack)
            logger.debug(
                "Persisted %d events and acknowledged %d messages in group %s",
                persisted_count,
                len(messages_to_ack),
                self._group_name,
            )

        return len(messages_to_ack)

    async def recover_pending_messages(
        self,
        db: AsyncSession,
        min_idle_ms: int = 30000,
        count: int = 50,
    ) -> int:
        """Autoclaim and process orphaned or unacknowledged messages idle for > min_idle_ms.

        Args:
            db: Async database session.
            min_idle_ms: Minimum idle time in milliseconds before a message is eligible for reclaim.
            count: Maximum entries to reclaim.

        Returns:
            Count of recovered messages successfully persisted and acknowledged.
        """
        await self.ensure_consumer_group()
        client = await self._get_client()

        try:
            claim_result = await client.xautoclaim(
                name=self._stream_key,
                groupname=self._group_name,
                consumername=self._consumer_id,
                min_idle_time=min_idle_ms,
                start_id="0-0",
                count=count,
            )
        except Exception as claim_err:
            logger.warning("xautoclaim failed: %s", claim_err)
            return 0

        # xautoclaim returns (next_start_id, messages, deleted_ids)
        messages = claim_result[1] if len(claim_result) > 1 else []
        if not messages:
            return 0

        recovered_to_ack: list[str] = []
        events_to_persist: list[TelemetryEventCreate] = []

        for msg_id, fields in messages:
            event = self._parse_message_to_event(msg_id, fields)
            if event is not None:
                events_to_persist.append(event)
            recovered_to_ack.append(msg_id)

        if events_to_persist:
            await TelemetryIngestionService.persist_events_batch(events_to_persist, db)

        if recovered_to_ack:
            await client.xack(self._stream_key, self._group_name, *recovered_to_ack)
            logger.info("Successfully recovered and acked %d pending messages", len(recovered_to_ack))

        return len(recovered_to_ack)

    async def get_pipeline_status(self, db: AsyncSession | None = None) -> PipelineStatusResponse:
        """Inspect and return end-to-end health and queue statistics for the telemetry pipeline.

        Args:
            db: Optional async database session to query total DB events.

        Returns:
            PipelineStatusResponse populated with diagnostic counters.
        """
        client = await self._get_client()
        redis_ok = False
        stream_len = 0
        group_exists = False
        pending_count = 0
        consumers_count = 0

        try:
            redis_ok = await client.ping()
            stream_len = await client.xlen(self._stream_key)
            # Inspect group info
            groups_info = await client.xinfo_groups(self._stream_key)
            for grp in groups_info:
                if grp.get("name") == self._group_name:
                    group_exists = True
                    pending_count = grp.get("pending", 0)
                    consumers_count = grp.get("consumers", 0)
                    break
        except Exception as r_err:
            logger.debug("Redis inspection encountered: %s", r_err)

        db_ok = False
        db_events_count = 0
        if db is not None:
            try:
                db_events_count = await TelemetryIngestionService.get_total_events_count(db)
                db_ok = True
            except Exception as db_err:
                logger.debug("Database inspection encountered: %s", db_err)

        return PipelineStatusResponse(
            redis_connected=redis_ok,
            stream_key=self._stream_key,
            stream_length=stream_len,
            consumer_group=self._group_name,
            consumer_group_exists=group_exists,
            pending_messages_count=pending_count,
            consumers_count=consumers_count,
            database_connected=db_ok,
            total_telemetry_events_count=db_events_count,
        )

    async def close(self) -> None:
        """Close connection if owned by this instance."""
        if self._owns_client and self._redis is not None:
            await self._redis.aclose()
            self._redis = None

