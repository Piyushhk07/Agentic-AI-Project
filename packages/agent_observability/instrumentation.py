"""Sync and async context managers for executions, steps, tools, and retries."""

from __future__ import annotations

import time
import uuid
from typing import TYPE_CHECKING, Any

from agent_observability.context import (
    ExecutionTraceContext,
    get_current_context,
    new_span_id,
    new_trace_id,
    reset_current_context,
    set_current_context,
)
from agent_observability.redaction import redact_dict

if TYPE_CHECKING:
    import contextvars

    from agent_observability.client import AgentObserver


class ToolScope:
    """Context manager tracking a single tool invocation (sync and async)."""

    def __init__(
        self,
        observer: AgentObserver,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self._observer = observer
        self._tool_name = tool_name
        self._arguments = redact_dict(arguments, extra_keys=observer.config.extra_redacted_keys)
        self._metadata = redact_dict(metadata, extra_keys=observer.config.extra_redacted_keys)
        self._span_id = new_span_id()
        self._parent_span_id: str | None = None
        self._start_ns = 0
        self._response: dict[str, Any] | None = None

    def record_output(self, response: dict[str, Any] | None) -> None:
        """Optionally attach sanitized tool response metadata."""
        self._response = redact_dict(response, extra_keys=self._observer.config.extra_redacted_keys)

    def _enter(self) -> ToolScope:
        ctx = get_current_context()
        self._start_ns = time.monotonic_ns()
        if ctx is not None:
            self._parent_span_id = ctx.current_span_id
            ctx.span_stack.append(self._span_id)
            self._observer.emit(
                event_type="tool.started",
                ctx=ctx,
                span_id=self._span_id,
                parent_span_id=self._parent_span_id,
                step_id=ctx.current_step_id,
                tool_name=self._tool_name,
                status="running",
                metadata={**self._metadata, "arguments": self._arguments},
            )
        return self

    def _exit(self, exc_type: type[BaseException] | None, exc_val: BaseException | None) -> None:
        duration_ms = max(0, (time.monotonic_ns() - self._start_ns) // 1_000_000)
        ctx = get_current_context()
        if ctx is not None:
            if ctx.span_stack and ctx.span_stack[-1] == self._span_id:
                ctx.span_stack.pop()
            if exc_val is not None:
                self._observer.emit(
                    event_type="tool.failed",
                    ctx=ctx,
                    span_id=self._span_id,
                    parent_span_id=self._parent_span_id,
                    step_id=ctx.current_step_id,
                    tool_name=self._tool_name,
                    duration_ms=duration_ms,
                    status="failed",
                    error_type=exc_type.__name__ if exc_type else type(exc_val).__name__,
                    error_message=str(exc_val),
                    metadata={**self._metadata, "arguments": self._arguments},
                )
            else:
                self._observer.emit(
                    event_type="tool.completed",
                    ctx=ctx,
                    span_id=self._span_id,
                    parent_span_id=self._parent_span_id,
                    step_id=ctx.current_step_id,
                    tool_name=self._tool_name,
                    duration_ms=duration_ms,
                    status="succeeded",
                    metadata={
                        **self._metadata,
                        "arguments": self._arguments,
                        "response": self._response or {},
                    },
                )

    def __enter__(self) -> ToolScope:
        return self._enter()

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool:
        self._exit(exc_type, exc_val)
        return False

    async def __aenter__(self) -> ToolScope:
        return self._enter()

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool:
        self._exit(exc_type, exc_val)
        return False


class StepScope:
    """Context manager tracking a logical agent execution step (sync and async)."""

    def __init__(
        self,
        observer: AgentObserver,
        name: str,
        step_type: str = "plan",
        step_input: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self._observer = observer
        self._name = name
        self._step_type = step_type
        self._input = redact_dict(step_input, extra_keys=observer.config.extra_redacted_keys)
        self._metadata = redact_dict(metadata, extra_keys=observer.config.extra_redacted_keys)
        self._output: dict[str, Any] | None = None
        self.step_id = uuid.uuid4()
        self._span_id = new_span_id()
        self._parent_span_id: str | None = None
        self._step_number = 1
        self._start_ns = 0

    def record_output(self, output: dict[str, Any] | None) -> None:
        """Optionally attach sanitized step output metadata."""
        self._output = redact_dict(output, extra_keys=self._observer.config.extra_redacted_keys)

    def tool(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> ToolScope:
        """Create a child ToolScope nested inside this step."""
        return ToolScope(self._observer, tool_name=tool_name, arguments=arguments, metadata=metadata)

    def _enter(self) -> StepScope:
        ctx = get_current_context()
        self._start_ns = time.monotonic_ns()
        if ctx is not None:
            ctx.step_counter += 1
            self._step_number = ctx.step_counter
            self._parent_span_id = ctx.current_span_id
            ctx.span_stack.append(self._span_id)
            ctx.step_stack.append(self.step_id)
            self._observer.emit(
                event_type="step.started",
                ctx=ctx,
                span_id=self._span_id,
                parent_span_id=self._parent_span_id,
                step_id=self.step_id,
                status="running",
                metadata={
                    **self._metadata,
                    "step_name": self._name,
                    "step_type": self._step_type,
                    "step_number": self._step_number,
                    "input": self._input,
                },
            )
        return self

    def _exit(self, exc_type: type[BaseException] | None, exc_val: BaseException | None) -> None:
        duration_ms = max(0, (time.monotonic_ns() - self._start_ns) // 1_000_000)
        ctx = get_current_context()
        if ctx is not None:
            if ctx.step_stack and ctx.step_stack[-1] == self.step_id:
                ctx.step_stack.pop()
            if ctx.span_stack and ctx.span_stack[-1] == self._span_id:
                ctx.span_stack.pop()
            base_meta = {
                **self._metadata,
                "step_name": self._name,
                "step_type": self._step_type,
                "step_number": self._step_number,
                "output": self._output or {},
            }
            if exc_val is not None:
                self._observer.emit(
                    event_type="step.failed",
                    ctx=ctx,
                    span_id=self._span_id,
                    parent_span_id=self._parent_span_id,
                    step_id=self.step_id,
                    duration_ms=duration_ms,
                    status="failed",
                    error_type=exc_type.__name__ if exc_type else type(exc_val).__name__,
                    error_message=str(exc_val),
                    metadata=base_meta,
                )
            else:
                self._observer.emit(
                    event_type="step.completed",
                    ctx=ctx,
                    span_id=self._span_id,
                    parent_span_id=self._parent_span_id,
                    step_id=self.step_id,
                    duration_ms=duration_ms,
                    status="succeeded",
                    metadata=base_meta,
                )

    def __enter__(self) -> StepScope:
        return self._enter()

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool:
        self._exit(exc_type, exc_val)
        return False

    async def __aenter__(self) -> StepScope:
        return self._enter()

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool:
        self._exit(exc_type, exc_val)
        return False


class ExecutionScope:
    """Context manager tracking a full agent execution lifecycle (sync and async)."""

    def __init__(
        self,
        observer: AgentObserver,
        task_id: str | None = None,
        execution_id: uuid.UUID | None = None,
        trace_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        flush_on_exit: bool = True,
    ) -> None:
        self._observer = observer
        self.execution_id = execution_id or uuid.uuid4()
        self.trace_id = trace_id or new_trace_id()
        self._root_span_id = new_span_id()
        self._task_id = task_id or f"task-{self.execution_id.hex[:12]}"
        self._metadata = redact_dict(metadata, extra_keys=observer.config.extra_redacted_keys)
        self._flush_on_exit = flush_on_exit
        self._start_ns = 0
        self._ctx: ExecutionTraceContext | None = None
        self._token: contextvars.Token[ExecutionTraceContext | None] | None = None

    def step(
        self,
        name: str,
        step_type: str = "plan",
        step_input: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> StepScope:
        """Create a StepScope inside this execution."""
        return StepScope(
            self._observer,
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
        """Create a ToolScope inside this execution."""
        return ToolScope(self._observer, tool_name=tool_name, arguments=arguments, metadata=metadata)

    def record_llm_call(
        self,
        model: str | None = None,
        total_tokens: int | None = None,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        duration_ms: int | None = None,
        error: Exception | None = None,
    ) -> None:
        """Record an LLM invocation with optional model/token metadata."""
        if self._ctx is None:
            return
        span = new_span_id()
        meta: dict[str, Any] = {}
        if model:
            meta["model"] = model
        if total_tokens is not None:
            meta["total_tokens"] = total_tokens
        if prompt_tokens is not None:
            meta["prompt_tokens"] = prompt_tokens
        if completion_tokens is not None:
            meta["completion_tokens"] = completion_tokens
        if error is not None:
            self._observer.emit(
                event_type="llm.failed",
                ctx=self._ctx,
                span_id=span,
                parent_span_id=self._ctx.current_span_id,
                step_id=self._ctx.current_step_id,
                duration_ms=duration_ms,
                status="failed",
                error_type=type(error).__name__,
                error_message=str(error),
                metadata=meta,
            )
        else:
            self._observer.emit(
                event_type="llm.completed",
                ctx=self._ctx,
                span_id=span,
                parent_span_id=self._ctx.current_span_id,
                step_id=self._ctx.current_step_id,
                duration_ms=duration_ms,
                status="succeeded",
                metadata=meta,
            )

    def record_retry(
        self,
        attempt: int,
        reason: str,
        tool_name: str | None = None,
        completed: bool = False,
    ) -> None:
        """Emit a retry.started or retry.completed event."""
        if self._ctx is None:
            return
        self._observer.emit(
            event_type="retry.completed" if completed else "retry.started",
            ctx=self._ctx,
            span_id=new_span_id(),
            parent_span_id=self._ctx.current_span_id,
            step_id=self._ctx.current_step_id,
            tool_name=tool_name,
            status="retrying" if not completed else "succeeded",
            metadata={"attempt": attempt, "reason": reason},
        )

    def _enter(self) -> ExecutionScope:
        self._start_ns = time.monotonic_ns()
        self._ctx = ExecutionTraceContext(
            execution_id=self.execution_id,
            agent_id=self._observer.config.agent_id,
            trace_id=self.trace_id,
            root_span_id=self._root_span_id,
        )
        self._token = set_current_context(self._ctx)
        self._observer.emit(
            event_type="execution.started",
            ctx=self._ctx,
            span_id=self._root_span_id,
            parent_span_id=None,
            status="running",
            metadata={
                **self._metadata,
                "agent_name": self._observer.config.agent_name,
                "task_id": self._task_id,
            },
        )
        return self

    def _exit(self, exc_type: type[BaseException] | None, exc_val: BaseException | None) -> None:
        duration_ms = max(0, (time.monotonic_ns() - self._start_ns) // 1_000_000)
        if self._ctx is not None:
            if exc_val is not None:
                self._observer.emit(
                    event_type="execution.failed",
                    ctx=self._ctx,
                    span_id=self._root_span_id,
                    parent_span_id=None,
                    duration_ms=duration_ms,
                    status="failed",
                    error_type=exc_type.__name__ if exc_type else type(exc_val).__name__,
                    error_message=str(exc_val),
                    metadata={**self._metadata, "task_id": self._task_id},
                )
            else:
                self._observer.emit(
                    event_type="execution.completed",
                    ctx=self._ctx,
                    span_id=self._root_span_id,
                    parent_span_id=None,
                    duration_ms=duration_ms,
                    status="succeeded",
                    metadata={**self._metadata, "task_id": self._task_id},
                )
        if self._token is not None:
            reset_current_context(self._token)
        if self._flush_on_exit:
            self._observer.flush()

    def __enter__(self) -> ExecutionScope:
        return self._enter()

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool:
        self._exit(exc_type, exc_val)
        return False

    async def __aenter__(self) -> ExecutionScope:
        return self._enter()

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool:
        self._exit(exc_type, exc_val)
        return False
