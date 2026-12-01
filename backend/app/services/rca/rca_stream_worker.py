"""Isolated Redis Streams Producer and Worker for Async Root Cause Analysis.

Uses a dedicated stream (``telemetry:rca_requests``) and consumer group
(``rca_consumer_group``) completely isolated from ``telemetry:events`` and
``telemetry:shadow_checkpoints``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import datetime
from typing import Any

import redis.asyncio as aioredis
from redis.exceptions import ResponseError

from app.core.config import settings
from app.db.session import AsyncSessionLocal
from app.services.rca.rca_service import RcaService

logger = logging.getLogger(__name__)


class RcaStreamProducer:
    """Publishes RCA investigation requests to the dedicated RCA Redis stream."""

    def __init__(
        self,
        redis_client: aioredis.Redis | None = None,
        stream_key: str | None = None,
    ) -> None:
        self._redis = redis_client
        self._stream_key = stream_key or settings.rca_redis_stream_key
        self._owns_client = redis_client is None

    async def _get_client(self) -> aioredis.Redis:
        if self._redis is None:
            self._redis = aioredis.from_url(
                settings.redis_url,
                decode_responses=True,
                encoding="utf-8",
            )
        return self._redis

    async def enqueue_rca(
        self,
        execution_id: uuid.UUID,
        analysis_type: str = "confirmed",
        prediction_id: uuid.UUID | None = None,
        cutoff_time: datetime | None = None,
    ) -> str | None:
        """Enqueue an RCA investigation request without blocking execution."""
        if not settings.rca_enabled:
            return None
        client = await self._get_client()
        payload = json.dumps(
            {
                "execution_id": str(execution_id),
                "analysis_type": analysis_type,
                "prediction_id": str(prediction_id) if prediction_id else None,
                "cutoff_time": cutoff_time.isoformat() if cutoff_time else None,
            }
        )
        entry_id = await client.xadd(
            self._stream_key,
            {
                "execution_id": str(execution_id),
                "analysis_type": analysis_type,
                "data": payload,
            },
        )
        return str(entry_id)

    async def close(self) -> None:
        if self._owns_client and self._redis is not None:
            await self._redis.aclose()
            self._redis = None


class RcaStreamWorker:
    """Bounded async consumer for ``telemetry:rca_requests``."""

    def __init__(
        self,
        redis_client: aioredis.Redis | None = None,
        stream_key: str | None = None,
        group_name: str | None = None,
        consumer_id: str | None = None,
    ) -> None:
        self._redis = redis_client
        self._stream_key = stream_key or settings.rca_redis_stream_key
        self._group_name = group_name or settings.rca_redis_stream_group
        self._consumer_id = consumer_id or "rca-worker-primary"
        self._owns_client = redis_client is None
        self._semaphore = asyncio.Semaphore(max(1, settings.rca_worker_concurrency))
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
        try:
            client = await self._get_client()
            stream_len = int(await client.xlen(self._stream_key))
            pending_info = await client.xpending(self._stream_key, self._group_name)
            pending_count = int(
                pending_info.get("pending", 0) if isinstance(pending_info, dict) else 0
            )
            return stream_len, pending_count
        except Exception:
            return 0, 0

    async def _process_entry(self, msg_id: str, fields: dict[str, Any]) -> bool:
        async with self._semaphore:
            try:
                raw = fields.get("data")
                data = json.loads(raw) if raw else fields
                exec_id = uuid.UUID(str(data["execution_id"]))
                analysis_type = str(data.get("analysis_type", "confirmed"))
                pred_id = uuid.UUID(data["prediction_id"]) if data.get("prediction_id") else None
                cutoff = (
                    datetime.fromisoformat(data["cutoff_time"])
                    if data.get("cutoff_time")
                    else None
                )

                if AsyncSessionLocal is None:
                    return False

                async with AsyncSessionLocal() as db:
                    await RcaService.analyze_execution(
                        execution_id=exec_id,
                        db=db,
                        analysis_type=analysis_type,  # type: ignore[arg-type]
                        prediction_id=pred_id,
                        cutoff_time=cutoff,
                    )

                client = await self._get_client()
                await client.xack(self._stream_key, self._group_name, msg_id)
                return True
            except Exception as exc:
                logger.warning("RCA worker failed on message %s: %s", msg_id, exc)
                return False

    async def consume_once(self, batch_size: int = 5, recover_pending: bool = True) -> int:
        await self.ensure_consumer_group()
        client = await self._get_client()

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
        if not tasks:
            return 0
        results = await asyncio.gather(*tasks, return_exceptions=True)
        return sum(1 for r in results if r is True)

    async def run_loop(self) -> None:
        self._running = True
        recover_pending = True
        try:
            while self._running:
                try:
                    await self.consume_once(batch_size=5, recover_pending=recover_pending)
                    recover_pending = False
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.debug("RCA worker loop error: %s", exc)
                await asyncio.sleep(0.25)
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

