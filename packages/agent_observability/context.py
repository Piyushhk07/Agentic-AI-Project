"""Async- and thread-safe execution/span context propagation using contextvars."""

from __future__ import annotations

import contextvars
import itertools
import uuid
from dataclasses import dataclass, field


@dataclass
class ExecutionTraceContext:
    """Mutable per-execution correlation and sequence state."""

    execution_id: uuid.UUID
    agent_id: uuid.UUID | None
    trace_id: str
    root_span_id: str
    _seq_counter: itertools.count[int] = field(default_factory=lambda: itertools.count(0))
    span_stack: list[str] = field(default_factory=list)
    step_stack: list[uuid.UUID] = field(default_factory=list)
    step_counter: int = 0

    def next_sequence(self) -> int:
        """Return the next monotonic sequence number for this execution."""
        return next(self._seq_counter)

    @property
    def current_span_id(self) -> str:
        """Return the active span ID or root span ID."""
        return self.span_stack[-1] if self.span_stack else self.root_span_id

    @property
    def current_step_id(self) -> uuid.UUID | None:
        """Return the active step UUID if inside a step."""
        return self.step_stack[-1] if self.step_stack else None


_CURRENT_CONTEXT: contextvars.ContextVar[ExecutionTraceContext | None] = contextvars.ContextVar(
    "agent_observability_execution_context",
    default=None,
)


def get_current_context() -> ExecutionTraceContext | None:
    """Return the active ExecutionTraceContext, if any."""
    return _CURRENT_CONTEXT.get()


def set_current_context(
    ctx: ExecutionTraceContext | None,
) -> contextvars.Token[ExecutionTraceContext | None]:
    """Bind an ExecutionTraceContext to the current async/thread context."""
    return _CURRENT_CONTEXT.set(ctx)


def reset_current_context(token: contextvars.Token[ExecutionTraceContext | None]) -> None:
    """Restore the previous ExecutionTraceContext."""
    _CURRENT_CONTEXT.reset(token)


def new_span_id() -> str:
    """Generate a compact 16-hex-char span identifier."""
    return uuid.uuid4().hex[:16]


def new_trace_id() -> str:
    """Generate a 32-hex-char trace identifier."""
    return uuid.uuid4().hex

