"""Function decorators for instrumenting sync and async agent steps and tools."""

from __future__ import annotations

import functools
import inspect
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, TypeVar

from agent_observability.instrumentation import StepScope, ToolScope

if TYPE_CHECKING:
    from agent_observability.client import AgentObserver

F = TypeVar("F", bound=Callable[..., Any])


def observe_step(
    observer: AgentObserver,
    name: str | None = None,
    step_type: str = "plan",
) -> Callable[[F], F]:
    """Decorator wrapping a sync or async function in a StepScope."""

    def decorator(func: F) -> F:
        step_name = name or func.__name__
        if inspect.iscoroutinefunction(func):

            @functools.wraps(func)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                async with StepScope(observer, name=step_name, step_type=step_type):
                    return await func(*args, **kwargs)

            return async_wrapper  # type: ignore[return-value]

        @functools.wraps(func)
        def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            with StepScope(observer, name=step_name, step_type=step_type):
                return func(*args, **kwargs)

        return sync_wrapper  # type: ignore[return-value]

    return decorator


def observe_tool(
    observer: AgentObserver,
    tool_name: str | None = None,
) -> Callable[[F], F]:
    """Decorator wrapping a sync or async tool function in a ToolScope."""

    def decorator(func: F) -> F:
        resolved_name = tool_name or func.__name__
        if inspect.iscoroutinefunction(func):

            @functools.wraps(func)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                async with ToolScope(observer, tool_name=resolved_name, arguments=kwargs):
                    return await func(*args, **kwargs)

            return async_wrapper  # type: ignore[return-value]

        @functools.wraps(func)
        def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            with ToolScope(observer, tool_name=resolved_name, arguments=kwargs):
                return func(*args, **kwargs)

        return sync_wrapper  # type: ignore[return-value]

    return decorator

