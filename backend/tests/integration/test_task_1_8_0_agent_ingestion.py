"""Integration tests for Task 1.8.0: agent auth, ingestion API, persistence, and shadow predictions."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_database_session
from app.db.models.agent_credential import AgentCredential
from app.db.models.execution import Execution, ExecutionStep, ToolCall
from app.db.models.telemetry import TelemetryEvent
from app.main import app
from app.services.prediction.shadow_prediction_service import ShadowPredictionService
from app.services.telemetry.stream_producer import StreamProducer


async def _register_and_issue_key(
    client: AsyncClient,
    admin_headers: dict[str, str],
    name: str | None = None,
) -> tuple[uuid.UUID, uuid.UUID, str]:
    agent_name = name or f"real-agent-{uuid.uuid4().hex[:8]}"
    reg_res = await client.post(
        "/api/v1/agents",
        json={"name": agent_name, "type": "custom", "config": {}},
        headers=admin_headers,
    )
    assert reg_res.status_code == 201
    agent_id = uuid.UUID(reg_res.json()["agent_id"])

    cred_res = await client.post(
        f"/api/v1/agents/{agent_id}/credentials",
        json={"label": "primary"},
        headers=admin_headers,
    )
    assert cred_res.status_code == 201
    body = cred_res.json()
    return agent_id, uuid.UUID(body["credential"]["credential_id"]), body["api_key"]


def _make_event(
    execution_id: uuid.UUID,
    event_type: str,
    seq: int,
    *,
    agent_id: uuid.UUID | None = None,
    step_id: uuid.UUID | None = None,
    tool_name: str | None = None,
    duration_ms: int | None = None,
    error_message: str | None = None,
    metadata: dict[str, Any] | None = None,
    timestamp: datetime | None = None,
    event_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    return {
        "event_id": str(event_id or uuid.uuid4()),
        "event_type": event_type,
        "schema_version": "1.0.0",
        "execution_id": str(execution_id),
        "agent_id": str(agent_id) if agent_id else None,
        "trace_id": f"trace-{execution_id.hex[:12]}",
        "span_id": f"span-{seq}",
        "parent_span_id": "span-0" if seq > 0 else None,
        "timestamp": (timestamp or datetime.now(UTC)).isoformat(),
        "sequence_number": seq,
        "step_id": str(step_id) if step_id else None,
        "tool_name": tool_name,
        "duration_ms": duration_ms,
        "status": "failed" if "failed" in event_type else "running",
        "error_type": "TimeoutError" if "failed" in event_type else None,
        "error_message": error_message,
        "metadata": metadata or {},
    }


@pytest.mark.asyncio
async def test_agent_credential_lifecycle_rbac_and_least_privilege(
    db_session: AsyncSession,
    admin_headers: dict[str, str],
    viewer_headers: dict[str, str],
) -> None:
    """Verify agent registration, hashed key storage, rotation, revocation, and RBAC isolation."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # VIEWER cannot register agents
        forbidden = await client.post(
            "/api/v1/agents",
            json={"name": "unauth-agent", "type": "custom", "config": {}},
            headers=viewer_headers,
        )
        assert forbidden.status_code == 403

        agent_id, cred_id, raw_key = await _register_and_issue_key(client, admin_headers)
        assert raw_key.startswith("agk_")

        # Raw key must never be persisted in DB
        cred_row = await db_session.get(AgentCredential, cred_id)
        assert cred_row is not None
        assert cred_row.key_hash != raw_key
        assert len(cred_row.key_hash) == 64

        # Agent key cannot access human RBAC endpoints
        human_endpoint = await client.get(
            "/api/v1/users",
            headers={"X-Agent-Key": raw_key},
        )
        assert human_endpoint.status_code == 401

        # Rotate key -> old key rejected, new key accepted
        rot_res = await client.post(
            f"/api/v1/agents/{agent_id}/credentials/{cred_id}/rotate",
            headers=admin_headers,
        )
        assert rot_res.status_code == 200
        new_cred_id = uuid.UUID(rot_res.json()["credential"]["credential_id"])
        new_key = rot_res.json()["api_key"]

        exec_id = uuid.uuid4()
        old_attempt = await client.post(
            "/api/v1/agent-events",
            json={"events": [_make_event(exec_id, "execution.started", 0)]},
            headers={"X-Agent-Key": raw_key},
        )
        assert old_attempt.status_code == 401

        new_attempt = await client.post(
            "/api/v1/agent-events",
            json={"events": [_make_event(exec_id, "execution.started", 0)]},
            headers={"X-Agent-Key": new_key},
        )
        assert new_attempt.status_code == 202

        # Revoke new key -> rejected immediately
        rev_res = await client.post(
            f"/api/v1/agents/{agent_id}/credentials/{new_cred_id}/revoke",
            headers=admin_headers,
        )
        assert rev_res.status_code == 200
        assert rev_res.json()["is_active"] is False

        revoked_attempt = await client.post(
            "/api/v1/agent-events",
            json={"events": [_make_event(exec_id, "execution.completed", 1)]},
            headers={"X-Agent-Key": new_key},
        )
        assert revoked_attempt.status_code == 401


@pytest.mark.asyncio
async def test_agent_ingestion_validation_spoofing_dedup_redaction_and_out_of_order(
    db_session: AsyncSession,
    admin_headers: dict[str, str],
) -> None:
    """Verify schema validation, spoofing rejection, idempotency, redaction, and out-of-order safety."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        agent1_id, _, key1 = await _register_and_issue_key(client, admin_headers)
        agent2_id, _, key2 = await _register_and_issue_key(client, admin_headers)

        # Invalid schema -> 422
        bad_schema = await client.post(
            "/api/v1/agent-events",
            json={"events": [{"event_type": "unknown.event"}]},
            headers={"X-Agent-Key": key1},
        )
        assert bad_schema.status_code == 422

        # Agent ID spoofing -> 403
        exec_id = uuid.uuid4()
        spoof_res = await client.post(
            "/api/v1/agent-events",
            json={"events": [_make_event(exec_id, "execution.started", 0, agent_id=agent2_id)]},
            headers={"X-Agent-Key": key1},
        )
        assert spoof_res.status_code == 403

        # Out-of-order step + tool + secret redaction + duplicate event_id
        step_id = uuid.uuid4()
        dup_event_id = uuid.uuid4()
        t0 = datetime.now(UTC)
        step_ev = _make_event(
            exec_id,
            "step.completed",
            1,
            step_id=step_id,
            duration_ms=42,
            metadata={
                "step_number": 1,
                "step_type": "retrieve",
                "api_key": "sk-secret-1234567890abcdef",
                "output": {"hits": 2},
            },
            timestamp=t0 + timedelta(seconds=1),
            event_id=dup_event_id,
        )
        tool_fail_ev = _make_event(
            exec_id,
            "tool.failed",
            2,
            step_id=step_id,
            tool_name="vector_db",
            duration_ms=15,
            error_message="Failed with Bearer mysecrettokenvalue123",
            timestamp=t0 + timedelta(seconds=2),
        )
        late_start_ev = _make_event(
            exec_id,
            "execution.started",
            0,
            timestamp=t0,
        )

        res1 = await client.post(
            "/api/v1/agent-events",
            json={"events": [step_ev, tool_fail_ev]},
            headers={"X-Agent-Key": key1},
        )
        assert res1.status_code == 202
        assert res1.json()["accepted"] == 2
        assert res1.json()["duplicates"] == 0

        # Resend duplicate + late execution.started
        res2 = await client.post(
            "/api/v1/agent-events",
            json={"events": [step_ev, late_start_ev]},
            headers={"X-Agent-Key": key1},
        )
        assert res2.status_code == 202
        assert res2.json()["accepted"] == 1
        assert res2.json()["duplicates"] == 1

        # Cross-agent execution association -> 403
        cross_exec = await client.post(
            "/api/v1/agent-events",
            json={"events": [_make_event(exec_id, "step.started", 3)]},
            headers={"X-Agent-Key": key2},
        )
        assert cross_exec.status_code == 403

        # Verify persistence & redaction
        db_session.expire_all()
        exec_row = await db_session.get(Execution, exec_id)
        assert exec_row is not None
        assert exec_row.agent_id == agent1_id
        assert exec_row.status == "running"

        step_count = await db_session.scalar(
            select(func.count()).select_from(ExecutionStep).where(ExecutionStep.execution_id == exec_id)
        )
        assert step_count == 1

        tc = await db_session.scalar(select(ToolCall).where(ToolCall.execution_id == exec_id))
        assert tc is not None
        assert tc.success is False
        assert tc.error_message is not None
        assert "mysecrettokenvalue123" not in tc.error_message

        tel_events = (
            await db_session.execute(
                select(TelemetryEvent).where(TelemetryEvent.execution_id == exec_id)
            )
        ).scalars().all()
        assert len(tel_events) == 3
        assert all("sk-secret" not in str(t.payload) for t in tel_events)


@pytest.mark.asyncio
async def test_agent_ingestion_redis_outage_db_outage_and_oversized_payload(
    admin_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify graceful DB persistence on Redis outage, 503 on DB outage, and 413 on oversized body."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        _, _, key = await _register_and_issue_key(client, admin_headers)

        # Oversized payload (> 512 KiB) -> 413
        huge_meta = {"blob": "x" * 600_000}
        oversized = await client.post(
            "/api/v1/agent-events",
            json={"events": [_make_event(uuid.uuid4(), "execution.started", 0, metadata=huge_meta)]},
            headers={"X-Agent-Key": key},
        )
        assert oversized.status_code == 413

        # Redis stream publish failure still succeeds in persisting to PostgreSQL
        async def broken_publish(*_args: Any, **_kwargs: Any) -> list[str]:
            raise ConnectionError("Redis stream down")

        monkeypatch.setattr(StreamProducer, "publish_batch", broken_publish)
        res_ok = await client.post(
            "/api/v1/agent-events",
            json={"events": [_make_event(uuid.uuid4(), "execution.started", 0)]},
            headers={"X-Agent-Key": key},
        )
        assert res_ok.status_code == 202
        assert res_ok.json()["accepted"] == 1

        # Database unavailable -> 503
        async def no_db():
            yield None

        app.dependency_overrides[get_database_session] = no_db
        try:
            db_down = await client.post(
                "/api/v1/agent-events",
                json={"events": [_make_event(uuid.uuid4(), "execution.started", 0)]},
                headers={"X-Agent-Key": key},
            )
            assert db_down.status_code == 503
        finally:
            app.dependency_overrides.pop(get_database_session, None)


@pytest.mark.asyncio
async def test_real_agent_inflight_shadow_prediction_compatibility(
    db_session: AsyncSession,
    admin_headers: dict[str, str],
) -> None:
    """Verify in-flight real agent events trigger eligible shadow checkpoints before completion."""
    ShadowPredictionService.load_model()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        _, _, key = await _register_and_issue_key(client, admin_headers)
        exec_id = uuid.uuid4()
        t0 = datetime.now(UTC)

        # Send execution.started + 2 completed steps WITHOUT execution.completed
        events = [
            _make_event(exec_id, "execution.started", 0, timestamp=t0),
            _make_event(
                exec_id,
                "step.completed",
                1,
                duration_ms=35,
                metadata={"step_number": 1, "step_type": "retrieve"},
                timestamp=t0 + timedelta(milliseconds=50),
            ),
            _make_event(
                exec_id,
                "step.completed",
                2,
                duration_ms=45,
                metadata={"step_number": 2, "step_type": "generate"},
                timestamp=t0 + timedelta(milliseconds=120),
            ),
        ]
        res = await client.post(
            "/api/v1/agent-events",
            json={"events": events},
            headers={"X-Agent-Key": key},
        )
        assert res.status_code == 202
        assert res.json()["shadow_checkpoints_enqueued"] >= 1

        # Execution is still in-flight ('running')
        db_session.expire_all()
        exec_row = await db_session.get(Execution, exec_id)
        assert exec_row is not None
        assert exec_row.status == "running"
        assert exec_row.completed_at is None

        # Shadow prediction service evaluates early_step_2 & mid_50pct cleanly with 23-feature model
        early_pred = await ShadowPredictionService.evaluate_checkpoint(
            execution_id=exec_id,
            checkpoint_policy="early_step_2",
            db=db_session,
        )
        assert early_pred is not None
        assert early_pred.execution_id == exec_id
        assert early_pred.checkpoint_policy == "early_step_2"
        assert 0.0 <= early_pred.calibrated_probability <= 1.0
        assert early_pred.threshold == pytest.approx(0.58)
        assert early_pred.feature_schema_version == "1.0.0"

        # Send step 3 (still in-flight) -> mid_50pct becomes eligible
        step3_res = await client.post(
            "/api/v1/agent-events",
            json={
                "events": [
                    _make_event(
                        exec_id,
                        "step.completed",
                        3,
                        duration_ms=55,
                        metadata={"step_number": 3, "step_type": "validate"},
                        timestamp=t0 + timedelta(milliseconds=190),
                    )
                ]
            },
            headers={"X-Agent-Key": key},
        )
        assert step3_res.status_code == 202

        mid_pred = await ShadowPredictionService.evaluate_checkpoint(
            execution_id=exec_id,
            checkpoint_policy="mid_50pct",
            db=db_session,
        )
        assert mid_pred is not None
        assert mid_pred.execution_id == exec_id
        assert mid_pred.checkpoint_policy == "mid_50pct"

        # Verify execution appears in executions API
        obs_res = await client.get(
            f"/api/v1/executions/{exec_id}",
            headers=admin_headers,
        )
        assert obs_res.status_code == 200
        assert obs_res.json()["status"] == "running"
