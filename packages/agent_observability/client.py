"""Primary AgentObserver client for framework-neutral agent instrumentation."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from agent_observability.batching import BoundedEventBatcher
from agent_observability.config import ObserverConfig
from agent_observability.context import ExecutionTraceContext
from agent_observability.events import AgentEvent, AgentEventType
from agent_observability.instrumentation import ExecutionScope, StepScope, ToolScope
from agent_observability.redaction import redact_dict
from agent_observability.transport import BaseTransport, HttpEventTransport, TransportStats

logger = logging.getLogger(__name__)


class AgentObserver:
    """Thread-safe, non-blocking client for instrumenting AI agent executions."""

    def __init__(
        self,
        agent_name: str,
        endpoint: str = "http://localhost:8000",
        api_key: str | None = None,
        agent_id: uuid.UUID | None = None,
        config: ObserverConfig | None = None,
        transport: BaseTransport | None = None,
    ) -> None:
        self.config = config or ObserverConfig(
            agent_name=agent_name,
            endpoint=endpoint,
            api_key=api_key,
            agent_id=agent_id,
        )
        self._transport = transport or HttpEventTransport(self.config)
        self._batcher = BoundedEventBatcher(
            transport=self._transport,
            max_batch_size=self.config.max_batch_size,
            max_queue_size=self.config.max_queue_size,
            flush_interval_seconds=self.config.flush_interval_seconds,
        )

    @property
    def stats(self) -> TransportStats:
        """Return delivery, retry, and drop counters."""
        return self._transport.stats

    def execution(
        self,
        task_id: str | None = None,
        execution_id: uuid.UUID | None = None,
        trace_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        flush_on_exit: bool = True,
    ) -> ExecutionScope:
        """Start an instrumented execution scope (usable with `with` or `async with`)."""
        return ExecutionScope(
            observer=self,
            task_id=task_id,
            execution_id=execution_id,
            trace_id=trace_id,
            metadata=metadata,
            flush_on_exit=flush_on_exit,
        )

    def step(
        self,
        name: str,
        step_type: str = "plan",
        step_input: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> StepScope:
        """Start an instrumented step scope inside an active execution."""
        return StepScope(
            observer=self,
            name=name,
            step_type=step_type,
            step_input=step_input,
            metadata=metadata,
        )

    def tool(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> ToolScope:
        """Start an instrumented tool scope inside an active execution or step."""
        return ToolScope(
            observer=self,
            tool_name=tool_name,
            arguments=arguments,
            metadata=metadata,
        )

    def emit(
        self,
        event_type: AgentEventType,
        ctx: ExecutionTraceContext,
        span_id: str,
        parent_span_id: str | None = None,
        step_id: uuid.UUID | None = None,
        tool_name: str | None = None,
        duration_ms: int | None = None,
        status: str | None = None,
        error_type: str | None = None,
        error_message: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> AgentEvent | None:
        """Construct, validate, redact, and enqueue an AgentEvent without blocking."""
        try:
            sanitized_meta = redact_dict(
                metadata,
                extra_keys=self.config.extra_redacted_keys,
            )
            event = AgentEvent(
                event_type=event_type,
                execution_id=ctx.execution_id,
                agent_id=ctx.agent_id,
                trace_id=ctx.trace_id,
                span_id=span_id,
                parent_span_id=parent_span_id,
                timestamp=datetime.now(UTC),
                sequence_number=ctx.next_sequence(),
                step_id=step_id,
                tool_name=tool_name,
                duration_ms=duration_ms,
                status=status,
                error_type=error_type,
                error_message=error_message,
                metadata=sanitized_meta,
            )
            self._batcher.enqueue(event)
            return event
        except Exception as exc:
            logger.warning("Failed to construct/enqueue agent event %s: %s", event_type, exc)
            if not self.config.fail_silent:
                raise
            return None

    def flush(self) -> None:
        """Flush buffered events synchronously."""
        self._batcher.flush()

    def shutdown(self, timeout_seconds: float = 2.0) -> None:
        """Flush remaining events and cleanly shut down background flusher."""
        self._batcher.shutdown(timeout_seconds=timeout_seconds)

