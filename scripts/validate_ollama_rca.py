"""Reproducible live Ollama RCA validation script for qwen2.5:1.5b-instruct-q4_K_M.

Usage (after `ollama serve` and `ollama pull qwen2.5:1.5b-instruct-q4_K_M`):
    .\\.venv\\Scripts\\python.exe scripts/validate_ollama_rca.py
"""

from __future__ import annotations

import asyncio
import json
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import settings  # noqa: E402
from app.schemas.rca_schemas import EvidenceItem  # noqa: E402
from app.services.rca.llm_client import OllamaRcaClient  # noqa: E402
from app.services.rca.rca_service import RcaAnalyzer  # noqa: E402


async def main() -> int:
    """Validate local Ollama model availability, JSON output, grounding, and latency."""
    OllamaRcaClient.reset_circuit_breaker()
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            tags = (
                await client.get(f"{settings.ollama_base_url.rstrip('/')}/api/tags")
            ).json()
    except Exception as exc:
        print(json.dumps({"status": "BLOCKED", "reason": f"Ollama unreachable: {exc}"}))
        return 1

    installed = [m.get("name") for m in tags.get("models", [])]
    if settings.ollama_rca_model not in installed:
        print(
            json.dumps(
                {
                    "status": "BLOCKED",
                    "configured_model": settings.ollama_rca_model,
                    "installed_models": installed,
                    "action": f"Run: ollama pull {settings.ollama_rca_model}",
                },
                indent=2,
            )
        )
        return 1

    now = datetime.now(UTC)
    sample_evidence = [
        EvidenceItem(
            evidence_id="ev_exec_start",
            evidence_type="execution_metadata",
            source_table="executions",
            source_record_id=str(uuid.uuid4()),
            timestamp=now,
            field_or_observation="started_at",
            summary="Execution started for agent_type=react, observed_status=failed",
        ),
        EvidenceItem(
            evidence_id="ev_tool_1",
            evidence_type="tool_call",
            source_table="tool_calls",
            source_record_id=str(uuid.uuid4()),
            timestamp=now,
            field_or_observation="tool_call.http_api",
            summary="Tool 'http_api' success=False latency=5012ms error='request timeout after 5000ms'",
        ),
    ]

    llm_out, latency_ms = await OllamaRcaClient.generate_grounded_rca(
        analysis_type="confirmed",
        observed_status="failed",
        evidence_items=sample_evidence,
    )
    if llm_out is None:
        print(json.dumps({"status": "FAILED", "latency_ms": latency_ms}))
        return 1

    valid_ids = {e.evidence_id for e in sample_evidence}
    accepted, rejected = RcaAnalyzer.validate_llm_output(llm_out, valid_ids)
    print(
        json.dumps(
            {
                "status": "PASSED",
                "model": settings.ollama_rca_model,
                "latency_ms": latency_ms,
                "accepted_hypotheses": len(accepted),
                "rejected_hypotheses": rejected,
                "primary_category": accepted[0].category if accepted else None,
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

