"""Deterministic real Python agent demonstration using agent_observability SDK.

NOTE: This demonstration uses deterministic local tools rather than an external
paid LLM API, validating end-to-end instrumentation, redaction, batching, and
authenticated event ingestion.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Any

# Allow running directly from repository root without editable install
_PACKAGES_DIR = Path(__file__).resolve().parents[1] / "packages"
if str(_PACKAGES_DIR) not in sys.path:
    sys.path.insert(0, str(_PACKAGES_DIR))

from agent_observability import (  # noqa: E402
    AgentObserver,
    GenericAgentAdapter,
    InMemoryTransport,
    ObserverConfig,
)


def lookup_knowledge_base(query: str) -> dict[str, Any]:
    """Deterministic local retrieval tool."""
    time.sleep(0.015)
    return {"matches": 2, "top_doc": f"runbook:{query[:32]}"}


def calculate_sla_budget(latency_ms: int) -> dict[str, Any]:
    """Deterministic local calculation tool."""
    time.sleep(0.01)
    return {"within_sla": latency_ms < 500, "remaining_ms": max(0, 500 - latency_ms)}


def failing_external_connector(endpoint: str) -> dict[str, Any]:
    """Deterministic failing tool simulating an upstream timeout."""
    time.sleep(0.01)
    raise TimeoutError(f"Simulated upstream timeout calling {endpoint}")


def run_demo_scenarios(observer: AgentObserver) -> dict[str, Any]:
    """Execute one successful and one intentionally failed instrumented agent run."""
    adapter = GenericAgentAdapter(observer)

    def successful_agent(query: str) -> dict[str, Any]:
        with adapter.step("retrieve_context", step_type="retrieve") as step1:
            with step1.tool("lookup_knowledge_base", arguments={"query": query}) as t1:
                kb_res = lookup_knowledge_base(query)
                t1.record_output(kb_res)
            step1.record_output({"docs_found": kb_res["matches"]})

        with adapter.step("evaluate_sla", step_type="validate") as step2:
            with step2.tool("calculate_sla_budget", arguments={"latency_ms": 25}) as t2:
                sla_res = calculate_sla_budget(25)
                t2.record_output(sla_res)
            step2.record_output(sla_res)

        return {"status": "ok", "docs": kb_res["matches"], "sla": sla_res["within_sla"]}

    def failing_agent(target: str) -> None:
        with adapter.step("prepare_request", step_type="plan") as step1:
            step1.record_output({"target": target})
        with adapter.step("invoke_connector", step_type="tool_call") as step2:
            with step2.tool("failing_external_connector", arguments={"endpoint": target}):
                failing_external_connector(target)

    success_result = adapter.run(successful_agent, "postgres_connection_pool", task_id="demo-success")

    failure_type: str | None = None
    try:
        adapter.run(failing_agent, "https://internal-mock.local/api", task_id="demo-failure")
    except TimeoutError as exc:
        failure_type = type(exc).__name__

    observer.flush()
    return {
        "success_result": success_result,
        "captured_failure_type": failure_type,
        "events_enqueued": observer.stats.events_enqueued,
        "events_sent": observer.stats.events_sent,
        "delivery_failures": observer.stats.delivery_failures,
    }


def main() -> None:
    """CLI entrypoint for running the deterministic agent demonstration."""
    parser = argparse.ArgumentParser(description="Deterministic Agent Observability SDK Demo")
    parser.add_argument("--endpoint", default="http://localhost:8000")
    parser.add_argument("--api-key", default=None)
    parser.add_argument("--agent-name", default="deterministic_demo_agent")
    parser.add_argument("--dry-run", action="store_true", help="Use InMemoryTransport")
    args = parser.parse_args()

    transport = InMemoryTransport() if args.dry_run else None
    observer = AgentObserver(
        agent_name=args.agent_name,
        config=ObserverConfig(
            agent_name=args.agent_name,
            endpoint=args.endpoint,
            api_key=args.api_key,
            fail_silent=True,
        ),
        transport=transport,
    )
    try:
        summary = run_demo_scenarios(observer)
        print("Demo summary:", summary)
    finally:
        observer.shutdown()


if __name__ == "__main__":
    main()

