"""Isolated Redis Streams Producer and Worker for Shadow-Mode Checkpoint Predictions.

Uses a dedicated stream (``telemetry:shadow_checkpoints``) and consumer group
(``shadow_prediction_group``) completely separate from ``telemetry:events``.
Never acknowledges or consumes production telemetry messages.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from typing import Any

import redis.asyncio as aioredis
from redis.exceptions import ResponseError

from app.core.config import settings
from app.db.session import AsyncSessionLocal
from app.services.prediction.shadow_prediction_service import ShadowPredictionService

logger = logging.getLogger(__name__)


class ShadowStreamProducer:
    """Publishes checkpoint trigger frames to the dedicated shadow Redis stream."""

    def __init__(
        self,
        redis_client: aioredis.Redis | None = None,
        stream_key: str | None = None,
    ) -> None:
        self._redis = redis_client
        self._stream_key = stream_key or settings.shadow_redis_stream_key
        self._owns_client = redis_client is None

    async def _get_client(self) -> aioredis.Redis:
        if self._redis is None:
            self._redis = aioredis.from_url(
                settings.redis_url,
                decode_responses=True,
                encoding="utf-8",
            )
        return self._redis

    async def enqueue_checkpoint(
        self,
        execution_id: uuid.UUID,
        checkpoint_policy: str,
    ) -> str | None:
        """Enqueue a checkpoint trigger non-blockingly; returns Redis entry ID or None."""
        if not settings.shadow_prediction_enabled:
            return None
        client = await self._get_client()
        payload = json.dumps(
            {
                "execution_id": str(execution_id),
                "checkpoint_policy": checkpoint_policy,
            }
        )
        entry_id = await client.xadd(
            self._stream_key,
            {
                "execution_id": str(execution_id),
                "checkpoint_policy": checkpoint_policy,
                "data": payload,
            },
        )
        return str(entry_id)

    async def enqueue_execution_checkpoints(
        self,
        execution_id: uuid.UUID,
        policies: tuple[str, ...] = ("early_step_2", "mid_50pct"),
    ) -> list[str]:
        """Enqueue all eligible checkpoint policies for an execution safely."""
        ids: list[str] = []
        for pol in policies:
            entry_id = await asyncio.wait_for(
                self.enqueue_checkpoint(execution_id, pol),
                timeout=1.0,
            )
            if entry_id is not None:
                ids.append(entry_id)
        return ids

    async def close(self) -> None:
        if self._owns_client and self._redis is not None:
            await self._redis.aclose()
            self._redis = None


class ShadowStreamWorker:
    """Bounded async consumer for ``telemetry:shadow_checkpoints``."""

    def __init__(
        self,
        redis_client: aioredis.Redis | None = None,
        stream_key: str | None = None,
        group_name: str | None = None,
        consumer_id: str | None = None,
    ) -> None:
        self._redis = redis_client
        self._stream_key = stream_key or settings.shadow_redis_stream_key
        self._group_name = group_name or settings.shadow_redis_stream_group
        self._consumer_id = consumer_id or "shadow-worker-primary"
        self._owns_client = redis_client is None
        self._semaphore = asyncio.Semaphore(max(1, settings.shadow_worker_concurrency))
        self._running = False

    async def _get_client(self) -> aioredis.Redis:
        if self._redis is None:
            self._redis = aioredis.from_url(
                settings.redis_url,
                decode_responses=True,
                encoding="utf-8",
            )
        return self._redis

    async def ensure_consumer_group(self) -> bool:
        client = await self._get_client()
        try:
            await client.xgroup_create(
                name=self._stream_key,
                groupname=self._group_name,
                id="0",
                mkstream=True,
            )
            return True
        except ResponseError as err:
            if "BUSYGROUP" in str(err):
                return True
            raise

    async def get_queue_stats(self) -> tuple[int, int]:
        """Return (stream_length, pending_messages_count) safely."""
        try:
            client = await self._get_client()
            stream_len = int(await client.xlen(self._stream_key))
            pending_info = await client.xpending(self._stream_key, self._group_name)
            pending_count = int(pending_info.get("pending", 0) if isinstance(pending_info, dict) else 0)
            return stream_len, pending_count
        except Exception:
            return 0, 0

    async def _process_entry(self, msg_id: str, fields: dict[str, Any]) -> bool:
        """Evaluate one shadow checkpoint message and XACK on idempotent completion."""
        async with self._semaphore:
            try:
                raw = fields.get("data")
                data = json.loads(raw) if raw else fields
                exec_id = uuid.UUID(str(data["execution_id"]))
                policy = str(data["checkpoint_policy"])

                if AsyncSessionLocal is None:
                    return False

                async with AsyncSessionLocal() as db:
                    await ShadowPredictionService.evaluate_checkpoint(
                        execution_id=exec_id,
                        checkpoint_policy=policy,
                        db=db,
                    )

                client = await self._get_client()
                await client.xack(self._stream_key, self._group_name, msg_id)
                return True
            except Exception as exc:
                logger.warning("Shadow worker failed on message %s: %s", msg_id, exc)
                return False

    async def consume_once(self, batch_size: int = 10, recover_pending: bool = True) -> int:
        """Consume pending (if any) or new messages from the shadow stream."""
        await self.ensure_consumer_group()
        client = await self._get_client()
        processed = 0

        stream_id = "0" if recover_pending else ">"
        entries = await client.xreadgroup(
            groupname=self._group_name,
            consumername=self._consumer_id,
            streams={self._stream_key: stream_id},
            count=batch_size,
            block=100 if stream_id == ">" else None,
        )
        if recover_pending and (not entries or not entries[0][1]):
            entries = await client.xreadgroup(
                groupname=self._group_name,
                consumername=self._consumer_id,
                streams={self._stream_key: ">"},
                count=batch_size,
                block=100,
            )

        if not entries:
            return 0

        tasks = [
            self._process_entry(msg_id, fields)
            for _stream, msg_list in entries
            for msg_id, fields in msg_list
        ]
        if tasks:
            results = await asyncio.gather(*tasks, return_exceptions=True)
            processed = sum(1 for r in results if r is True)
        return processed

    async def trim_acknowledged(self, max_retention: int = 10000) -> int:
        """Safely trim only acknowledged entries when stream exceeds max_retention.

        Never trims any unconsumed entry (> last_delivered_id) or any pending
        entry in the consumer group's PEL.
        """
        client = await self._get_client()
        stream_len = int(await client.xlen(self._stream_key))
        if stream_len <= max_retention:
            return 0

        groups = await client.xinfo_groups(self._stream_key)
        last_delivered_id: str | None = None
        for grp in groups:
            if grp.get("name") == self._group_name:
                last_delivered_id = grp.get("last-delivered-id")
                break
        if not last_delivered_id or last_delivered_id == "0-0":
            return 0

        pending_info = await client.xpending(self._stream_key, self._group_name)
        min_pending_id = (
            pending_info.get("min") if isinstance(pending_info, dict) else None
        )

        # Safe upper bound: strictly <= both last_delivered_id and min_pending_id
        safe_id = last_delivered_id
        if min_pending_id:
            p_ms, p_seq = (int(x) for x in str(min_pending_id).split("-"))
            d_ms, d_seq = (int(x) for x in str(last_delivered_id).split("-"))
            if (p_ms, p_seq) <= (d_ms, d_seq):
                # Keep min_pending_id and everything after it
                safe_id = f"{p_ms}-{max(0, p_seq - 1)}" if p_seq > 0 else f"{max(0, p_ms - 1)}-0"

        trimmed = await client.xtrim(self._stream_key, minid=safe_id, approximate=False)
        return int(trimmed)

    async def run_loop(self) -> None:
        """Background worker loop cancelled cleanly on application shutdown."""
        self._running = True
        recover_pending = True
        try:
            while self._running:
                try:
                    await self.consume_once(batch_size=10, recover_pending=recover_pending)
                    recover_pending = False
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.debug("Shadow worker loop error: %s", exc)
                await asyncio.sleep(0.2)
        except asyncio.CancelledError:
            self._running = False
            raise
        finally:
            self._running = False

    @property
    def is_running(self) -> bool:
        return self._running

    async def close(self) -> None:
        self._running = False
        if self._owns_client and self._redis is not None:
            await self._redis.aclose()
            self._redis = None

