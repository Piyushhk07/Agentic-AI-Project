"""Unit tests for Redis StreamProducer.

Verifies event serialization, Redis connection, and backpressure handling.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from redis.exceptions import ResponseError

from app.core.exceptions import StreamBackpressureError
from app.schemas.telemetry_schemas import TelemetryEventCreate
from app.services.telemetry.stream_producer import StreamProducer


@pytest.mark.asyncio
async def test_stream_producer_serialization():
    """Verify event is serialized to key-value fields with JSON data payload."""
    producer = StreamProducer(redis_client=AsyncMock(), stream_key="test:stream")
    event = TelemetryEventCreate(
        event_id=uuid.uuid4(),
        execution_id=uuid.uuid4(),
        event_type="step_start",
        severity="info",
        created_at=datetime.now(UTC),
        payload={"step_number": 1, "action": "test"},
    )

    fields = producer._serialize_event_to_fields(event)
    assert fields["event_id"] == str(event.event_id)
    assert fields["execution_id"] == str(event.execution_id)
    assert fields["event_type"] == "step_start"
    assert fields["severity"] == "info"

    parsed = json.loads(fields["data"])
    assert parsed["event_id"] == str(event.event_id)
    assert parsed["payload"]["action"] == "test"


@pytest.mark.asyncio
async def test_stream_producer_publish_event():
    """Verify publish_event invokes xadd on the Redis client."""
    mock_redis = AsyncMock()
    mock_redis.xadd.return_value = "1795119000000-0"

    producer = StreamProducer(redis_client=mock_redis, stream_key="test:stream")
    event = TelemetryEventCreate(
        execution_id=uuid.uuid4(),
        event_type="execution_start",
        severity="info",
    )

    entry_id = await producer.publish_event(event)
    assert entry_id == "1795119000000-0"
    mock_redis.xadd.assert_awaited_once()


@pytest.mark.asyncio
async def test_stream_producer_backpressure_error():
    """Verify OOM from Redis raises StreamBackpressureError."""
    mock_redis = AsyncMock()
    mock_redis.xadd.side_effect = ResponseError("OOM command not allowed when used memory > 'maxmemory'")

    producer = StreamProducer(redis_client=mock_redis, stream_key="test:stream")
    event = TelemetryEventCreate(
        execution_id=uuid.uuid4(),
        event_type="execution_start",
        severity="info",
    )

    with pytest.raises(StreamBackpressureError) as exc_info:
        await producer.publish_event(event)

    assert "backpressure" in str(exc_info.value).lower()

