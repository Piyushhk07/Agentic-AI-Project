"""Integration tests for Redis Streams Telemetry Pipeline, Consumer Groups, and API Routes.

Runs against live PostgreSQL and Redis services to verify:
- Realistic end-to-end telemetry generation and Redis stream publishing
- Consumer group consumption with XACK only after DB commit
- Pending message recovery using XAUTOCLAIM
- API endpoints: /executions/simulate, /batch, /steps, /telemetry, /pipeline/status
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.services.agents.simulator import AgentExecutionSimulator
from app.services.telemetry.ingestion_service import TelemetryIngestionService
from app.services.telemetry.stream_consumer import StreamConsumer
from app.services.telemetry.stream_producer import StreamProducer
from app.services.telemetry.telemetry_generator import TelemetryGenerator


@pytest.mark.asyncio
async def test_redis_streams_publish_and_consume(db_session: AsyncSession) -> None:
    """Verify events are published to Redis Streams, consumed, persisted to DB, and acknowledged."""
    test_stream = f"test:telemetry:{uuid.uuid4().hex[:8]}"
    test_group = f"test_group_{uuid.uuid4().hex[:6]}"

    producer = StreamProducer(stream_key=test_stream)
    consumer = StreamConsumer(stream_key=test_stream, group_name=test_group)

    try:
        # 1. Generate simulated execution and telemetry
        sim = AgentExecutionSimulator(seed=42).simulate(scenario="success")
        events = TelemetryGenerator.generate_events_for_execution(sim)
        assert len(events) >= 5

        # 2. Publish to Redis stream
        msg_ids = await producer.publish_batch(events)
        assert len(msg_ids) == len(events)

        stream_len = await producer.get_stream_length()
        assert stream_len == len(events)

        # 3. Consume via consumer group and persist to PostgreSQL
        processed_count = await consumer.consume_batch(db=db_session, count=100, block_ms=500)
        assert processed_count == len(events)

        # 4. Verify telemetry records exist in PostgreSQL
        persisted_events = await TelemetryIngestionService.get_events_by_execution(sim.execution_id, db_session)
        assert len(persisted_events) == len(events)

        # 5. Verify all messages acknowledged (pending count should be 0)
        client = await consumer._get_client()
        pending_info = await client.xpending(test_stream, test_group)
        assert pending_info["pending"] == 0

    finally:
        # Cleanup test stream
        client = await producer._get_client()
        await client.delete(test_stream)
        await producer.close()
        await consumer.close()


@pytest.mark.asyncio
async def test_unacknowledged_message_recovery(db_session: AsyncSession) -> None:
    """Verify that unacknowledged messages left in PEL are recovered by autoclaim and acked."""
    test_stream = f"test:telemetry:recovery:{uuid.uuid4().hex[:8]}"
    test_group = f"recovery_group_{uuid.uuid4().hex[:6]}"

    producer = StreamProducer(stream_key=test_stream)
    consumer_1 = StreamConsumer(stream_key=test_stream, group_name=test_group, consumer_id="worker-1")
    consumer_2 = StreamConsumer(stream_key=test_stream, group_name=test_group, consumer_id="worker-2")

    try:
        await consumer_1.ensure_consumer_group()

        # Publish 2 events
        sim = AgentExecutionSimulator(seed=99).simulate(scenario="api_failure")
        events = TelemetryGenerator.generate_events_for_execution(sim)[:2]
        await producer.publish_batch(events)

        # Worker 1 reads messages but does NOT ack them
        client = await consumer_1._get_client()
        read_msgs = await client.xreadgroup(
            groupname=test_group,
            consumername="worker-1",
            streams={test_stream: ">"},
            count=10,
        )
        assert len(read_msgs[0][1]) == 2

        # Check pending entries in consumer group
        pending_info = await client.xpending(test_stream, test_group)
        assert pending_info["pending"] == 2

        # Worker 2 runs recovery with min_idle_ms=0 to reclaim and process
        recovered_count = await consumer_2.recover_pending_messages(db=db_session, min_idle_ms=0, count=10)
        assert recovered_count == 2

        # Verify pending entries dropped to 0
        pending_after = await client.xpending(test_stream, test_group)
        assert pending_after["pending"] == 0

    finally:
        client = await producer._get_client()
        await client.delete(test_stream)
        await producer.close()
        await consumer_1.close()
        await consumer_2.close()


@pytest.mark.asyncio
async def test_api_simulate_execution(
    async_client: AsyncClient,
    operator_headers: dict[str, str],
) -> None:
    """Test POST /api/v1/executions/simulate triggers simulation and persists trace."""
    payload: dict[str, Any] = {
        "scenario": "success",
        "task_description": "Integration test autonomous run",
        "seed": 777,
        "publish_to_stream": True,
        "persist_to_db": True,
    }

    response = await async_client.post(
        "/api/v1/executions/simulate",
        json=payload,
        headers=operator_headers,
    )
    assert response.status_code == 201
    data = response.json()

    assert "execution_id" in data
    assert data["scenario"] == "success"
    assert data["status"] == "succeeded"
    assert data["step_count"] == 5
    assert data["tool_call_count"] == 2
    assert data["telemetry_event_count"] >= 5
    assert len(data["stream_message_ids"]) == data["telemetry_event_count"]

    exec_id = data["execution_id"]

    # Verify GET /executions/{execution_id}
    detail_res = await async_client.get(f"/api/v1/executions/{exec_id}")
    assert detail_res.status_code == 200
    detail_data = detail_res.json()
    assert detail_data["execution_id"] == exec_id
    assert len(detail_data["steps"]) == 5
    assert len(detail_data["tool_calls"]) == 2

    # Verify GET /executions/{execution_id}/steps
    steps_res = await async_client.get(f"/api/v1/executions/{exec_id}/steps")
    assert steps_res.status_code == 200
    steps_data = steps_res.json()
    assert len(steps_data) == 5
    assert steps_data[0]["step_number"] == 1
    assert steps_data[0]["step_type"] == "plan"


@pytest.mark.asyncio
async def test_api_simulate_batch(
    async_client: AsyncClient,
    operator_headers: dict[str, str],
) -> None:
    """Test POST /api/v1/executions/simulate/batch executes multi-scenario batch."""
    payload: dict[str, Any] = {
        "count": 3,
        "scenarios": ["success", "tool_timeout", "rate_limit"],
        "seed": 888,
        "publish_to_stream": True,
        "persist_to_db": True,
    }

    response = await async_client.post(
        "/api/v1/executions/simulate/batch",
        json=payload,
        headers=operator_headers,
    )
    assert response.status_code == 201
    data = response.json()
    assert isinstance(data, list)
    assert len(data) == 3

    assert data[0]["scenario"] == "success"
    assert data[0]["status"] == "succeeded"

    assert data[1]["scenario"] == "tool_timeout"
    assert data[1]["status"] == "timeout"

    assert data[2]["scenario"] == "rate_limit"
    assert data[2]["status"] == "failed"


@pytest.mark.asyncio
async def test_api_pipeline_status(async_client: AsyncClient) -> None:
    """Test GET /api/v1/telemetry/pipeline/status reports valid health counters."""
    response = await async_client.get("/api/v1/telemetry/pipeline/status")
    assert response.status_code == 200
    data = response.json()

    assert data["redis_connected"] is True
    assert data["database_connected"] is True
    assert data["stream_key"] == settings.redis_stream_key
    assert data["consumer_group"] == settings.redis_stream_group
    assert isinstance(data["stream_length"], int)
    assert isinstance(data["total_telemetry_events_count"], int)


@pytest.mark.asyncio
async def test_api_execution_not_found_404(async_client: AsyncClient) -> None:
    """Verify querying non-existent execution UUID yields 404."""
    random_id = str(uuid.uuid4())
    response = await async_client.get(f"/api/v1/executions/{random_id}")
    assert response.status_code == 404
    assert "not found" in response.json()["detail"].lower()

