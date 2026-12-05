"""Framework adapter foundation for generic Python agents and LangGraph interface."""

from __future__ import annotations

import importlib.util
from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import Any

from agent_observability.client import AgentObserver
from agent_observability.instrumentation import StepScope, ToolScope


class BaseFrameworkAdapter(ABC):
    """Abstract adapter interface mapping framework lifecycle hooks to AgentObserver."""

    def __init__(self, observer: AgentObserver) -> None:
        self.observer = observer

    @property
    @abstractmethod
    def framework_name(self) -> str:
        """Return the canonical framework identifier."""

    @abstractmethod
    def run(self, fn: Callable[..., Any], *args: Any, task_id: str | None = None, **kwargs: Any) -> Any:
        """Execute an agent callable inside an instrumented execution scope."""


class GenericAgentAdapter(BaseFrameworkAdapter):
    """Framework-neutral adapter for plain Python and tool-calling agents."""

    @property
    def framework_name(self) -> str:
        return "custom"

    def run(self, fn: Callable[..., Any], *args: Any, task_id: str | None = None, **kwargs: Any) -> Any:
        """Run a synchronous Python agent function inside an observed execution."""
        with self.observer.execution(task_id=task_id, metadata={"framework": self.framework_name}):
            return fn(*args, **kwargs)

    async def arun(
        self,
        fn: Callable[..., Any],
        *args: Any,
        task_id: str | None = None,
        **kwargs: Any,
    ) -> Any:
        """Run an async Python agent coroutine inside an observed execution."""
        async with self.observer.execution(
            task_id=task_id,
            metadata={"framework": self.framework_name},
        ):
            return await fn(*args, **kwargs)

    def step(self, name: str, step_type: str = "plan") -> StepScope:
        """Return a StepScope for manual step instrumentation."""
        return self.observer.step(name=name, step_type=step_type)

    def tool(self, tool_name: str, arguments: dict[str, Any] | None = None) -> ToolScope:
        """Return a ToolScope for manual tool instrumentation."""
        return self.observer.tool(tool_name=tool_name, arguments=arguments)


class LangGraphAdapterInterface(BaseFrameworkAdapter):
    """Documented LangGraph adapter contract (deferred until langgraph is installed).

    In the next milestone, a concrete LangGraph callback handler will subscribe to
    graph node transitions (`on_chain_start`/`on_chain_end`), LLM calls, and tool nodes,
    emitting canonical `step.*`, `llm.*`, and `tool.*` events via `AgentObserver`.
    """

    @property
    def framework_name(self) -> str:
        return "langgraph"

    @staticmethod
    def is_supported() -> bool:
        """Return True if `langgraph` is installed in the current Python environment."""
        return importlib.util.find_spec("langgraph") is not None

    def run(self, fn: Callable[..., Any], *args: Any, task_id: str | None = None, **kwargs: Any) -> Any:
        """Deferred until `langgraph` runtime dependency is added."""
        raise NotImplementedError(
            "LangGraphAdapterInterface is a documented interface for Task 1.8.0; "
            "install langgraph and implement node callbacks in the next integration milestone."
        )

