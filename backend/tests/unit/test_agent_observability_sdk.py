"""Unit tests for the framework-neutral agent_observability Python SDK."""

from __future__ import annotations

import json
import uuid

import httpx
import pytest

from agent_observability import (
    EVENT_SCHEMA_VERSION,
    REDACTED,
    AgentEvent,
    AgentObserver,
    GenericAgentAdapter,
    HttpEventTransport,
    InMemoryTransport,
    LangGraphAdapterInterface,
    ObserverConfig,
    observe_step,
    observe_tool,
    redact_dict,
)
from agent_observability.batching import BoundedEventBatcher


def test_sdk_sync_execution_step_tool_and_context_propagation() -> None:
    """Verify lifecycle events, parent-child spans, monotonic sequences, and canonical JSON."""
    transport = InMemoryTransport()
    observer = AgentObserver(
        agent_name="unit_test_agent",
        agent_id=uuid.uuid4(),
        transport=transport,
    )
    try:
        with observer.execution(task_id="task-123") as exec_scope:
            with exec_scope.step("retrieve", step_type="retrieve") as step_scope:
                with step_scope.tool("vector_search", arguments={"top_k": 3}) as tool_scope:
                    tool_scope.record_output({"hits": 3})
                step_scope.record_output({"ok": True})
            exec_scope.record_llm_call(model="qwen2.5:1.5b", total_tokens=120, duration_ms=45)
            exec_scope.record_retry(attempt=1, reason="transient_timeout", tool_name="vector_search")
    finally:
        observer.shutdown()

    types = [e.event_type for e in transport.events]
    assert types == [
        "execution.started",
        "step.started",
        "tool.started",
        "tool.completed",
        "step.completed",
        "llm.completed",
        "retry.started",
        "execution.completed",
    ]
    assert [e.sequence_number for e in transport.events] == list(range(len(transport.events)))
    assert all(e.schema_version == EVENT_SCHEMA_VERSION for e in transport.events)
    assert all(e.timestamp.tzinfo is not None for e in transport.events)

    exec_started = transport.events[0]
    step_started = transport.events[1]
    tool_started = transport.events[2]
    assert step_started.parent_span_id == exec_started.span_id
    assert tool_started.parent_span_id == step_started.span_id
    assert tool_started.step_id == step_started.step_id

    parsed = json.loads(tool_started.to_canonical_json())
    assert parsed["tool_name"] == "vector_search"


@pytest.mark.asyncio
async def test_sdk_async_execution_and_decorators() -> None:
    """Verify async context managers, @observe_step, @observe_tool, and exception capture."""
    transport = InMemoryTransport()
    observer = AgentObserver(agent_name="async_agent", transport=transport)

    @observe_step(observer, name="async_plan", step_type="plan")
    async def run_plan() -> str:
        return await call_async_tool(query="health")

    @observe_tool(observer, tool_name="async_lookup")
    async def call_async_tool(query: str) -> str:
        if query == "fail":
            raise RuntimeError("boom")
        return "ok"

    try:
        async with observer.execution(task_id="async-ok"):
            res = await run_plan()
            assert res == "ok"

        with pytest.raises(ValueError, match="intentional"):
            async with observer.execution(task_id="async-fail"):
                async with observer.step("bad_step", step_type="validate"):
                    raise ValueError("intentional")
    finally:
        observer.shutdown()

    event_types = [e.event_type for e in transport.events]
    assert "tool.completed" in event_types
    assert "step.failed" in event_types
    assert "execution.failed" in event_types
    failed_exec = [e for e in transport.events if e.event_type == "execution.failed"][0]
    assert failed_exec.error_type == "ValueError"
    assert failed_exec.error_message == "intentional"


def test_sdk_secret_redaction() -> None:
    """Verify API keys, Bearer tokens, cookies, passwords, and prompts are redacted."""
    scrubbed = redact_dict(
        {
            "api_key": "sk-live-1234567890abcdef",
            "authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.secret.sig",
            "cookie": "refresh_token=abc123",
            "prompt": "System secret instructions",
            "nested": {
                "notes": "Using agk_testtoken1234567890 and password=MySecretPassword!",
                "safe_count": 4,
            },
        }
    )
    assert scrubbed["api_key"] == REDACTED
    assert scrubbed["authorization"] == REDACTED
    assert scrubbed["cookie"] == REDACTED
    assert scrubbed["prompt"] == REDACTED
    assert "sk-live" not in str(scrubbed)
    assert "agk_testtoken" not in str(scrubbed)
    assert "MySecretPassword" not in str(scrubbed)
    assert scrubbed["nested"]["safe_count"] == 4


def test_sdk_http_transport_retry_and_graceful_failure() -> None:
    """Verify bounded retries on 503 and fail-silent degradation when backend is down."""
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        assert request.headers["X-Agent-Key"] == "agk_test_key_12345"
        if attempts < 2:
            return httpx.Response(503, json={"detail": "busy"})
        return httpx.Response(202, json={"accepted": 1})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    cfg = ObserverConfig(
        agent_name="retry_agent",
        api_key="agk_test_key_12345",
        max_retries=2,
        backoff_base_seconds=0.01,
        backoff_max_seconds=0.02,
    )
    transport = HttpEventTransport(cfg, client=client)
    ev = AgentEvent(
        event_type="execution.started",
        execution_id=uuid.uuid4(),
        trace_id="trace1",
        span_id="span1",
        sequence_number=0,
    )
    assert transport.send_batch([ev]) is True
    assert attempts == 2
    assert transport.stats.retries_attempted == 1
    assert transport.stats.events_sent == 1

    # Always-failing transport degrades gracefully without raising
    fail_client = httpx.Client(
        transport=httpx.MockTransport(lambda _r: httpx.Response(500, json={"detail": "down"}))
    )
    fail_transport = HttpEventTransport(cfg, client=fail_client)
    assert fail_transport.send_batch([ev]) is False
    assert fail_transport.stats.delivery_failures == 1


def test_sdk_bounded_batching_and_adapters() -> None:
    """Verify bounded queue backpressure drop-oldest behavior and framework adapters."""
    transport = InMemoryTransport(should_fail=False)
    batcher = BoundedEventBatcher(
        transport=transport,
        max_batch_size=5,
        max_queue_size=10,
        flush_interval_seconds=60.0,
    )
    exec_id = uuid.uuid4()
    for i in range(15):
        batcher.enqueue(
            AgentEvent(
                event_type="step.started",
                execution_id=exec_id,
                trace_id="t1",
                span_id=f"s{i}",
                sequence_number=i,
            )
        )
    batcher.shutdown(timeout_seconds=1.0)
    assert transport.stats.events_dropped >= 5
    assert transport.stats.events_sent <= 10

    obs = AgentObserver(agent_name="adapter_agent", transport=InMemoryTransport())
    try:
        generic = GenericAgentAdapter(obs)
        assert generic.framework_name == "custom"
        assert generic.run(lambda x: x + 1, 41, task_id="generic-1") == 42

        lg = LangGraphAdapterInterface(obs)
        assert lg.framework_name == "langgraph"
        assert lg.is_supported() is False
        with pytest.raises(NotImplementedError):
            lg.run(lambda: None)
    finally:
        obs.shutdown()

