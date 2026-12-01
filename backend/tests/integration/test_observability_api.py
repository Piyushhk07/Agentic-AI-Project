"""Integration tests for the Observability API endpoints.

Tests exercise all 7 observability endpoints through the full FastAPI stack
using ASGITransport (no live server started). Database and Redis may or may
not be available; tests gracefully handle the DB-unavailable path and assert
the correct response shapes in both cases.

Endpoints under test:
  GET /api/v1/observability/overview
  GET /api/v1/observability/executions
  GET /api/v1/observability/latency
  GET /api/v1/observability/tools
  GET /api/v1/observability/telemetry
  GET /api/v1/observability/infrastructure
  GET /api/v1/observability/health
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app

# ---------------------------------------------------------------------------
# Shared client helper
# ---------------------------------------------------------------------------


async def _client() -> AsyncClient:
    """Return a configured test AsyncClient."""
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


# ---------------------------------------------------------------------------
# /overview
# ---------------------------------------------------------------------------


class TestPlatformOverview:
    """Tests for GET /api/v1/observability/overview."""

    @pytest.mark.asyncio
    async def test_overview_returns_200(self) -> None:
        """Endpoint returns HTTP 200 regardless of DB state."""
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/observability/overview")
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_overview_response_has_required_fields(self) -> None:
        """Response body contains all required top-level fields."""
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/observability/overview")
        data = response.json()
        assert "platform_status" in data
        assert "executions" in data
        assert "latency" in data
        assert "telemetry" in data
        assert "infrastructure" in data
        assert "computed_at" in data

    @pytest.mark.asyncio
    async def test_overview_platform_status_valid(self) -> None:
        """platform_status is one of the valid health states."""
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/observability/overview")
        data = response.json()
        assert data["platform_status"] in ("HEALTHY", "DEGRADED", "UNHEALTHY", "UNKNOWN")

    @pytest.mark.asyncio
    async def test_overview_with_window_param(self) -> None:
        """?window=1h is accepted and echoed in nested executions.window."""
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/observability/overview?window=1h")
        assert response.status_code == 200
        data = response.json()
        assert data["executions"]["window"] == "1h"


# ---------------------------------------------------------------------------
# /executions
# ---------------------------------------------------------------------------


class TestExecutionMetrics:
    """Tests for GET /api/v1/observability/executions."""

    @pytest.mark.asyncio
    async def test_executions_returns_200(self) -> None:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/observability/executions")
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_executions_response_schema(self) -> None:
        """Response has correct numeric fields and rates in [0, 1]."""
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/observability/executions")
        data = response.json()
        for field in ("total", "succeeded", "failed", "timed_out", "cancelled", "pending", "running"):
            assert field in data
            assert isinstance(data[field], int)
            assert data[field] >= 0
        assert 0.0 <= data["success_rate"] <= 1.0
        assert 0.0 <= data["failure_rate"] <= 1.0

    @pytest.mark.asyncio
    async def test_executions_window_param_1h(self) -> None:
        """?window=1h is accepted and returned in response."""
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/observability/executions?window=1h")
        assert response.status_code == 200
        assert response.json()["window"] == "1h"

    @pytest.mark.asyncio
    async def test_executions_window_param_5m_default(self) -> None:
        """Default window is 5m."""
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/observability/executions")
        assert response.json()["window"] == "5m"

    @pytest.mark.asyncio
    async def test_executions_invalid_window_returns_422(self) -> None:
        """Invalid window value returns HTTP 422 Unprocessable Entity."""
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/observability/executions?window=invalid")
        assert response.status_code == 422


# ---------------------------------------------------------------------------
# /latency
# ---------------------------------------------------------------------------


class TestLatencyMetrics:
    """Tests for GET /api/v1/observability/latency."""

    @pytest.mark.asyncio
    async def test_latency_returns_200(self) -> None:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/observability/latency")
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_latency_schema_with_no_data(self) -> None:
        """With no completed executions, sample_count=0 and percentiles may be None."""
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/observability/latency")
        data = response.json()
        assert "sample_count" in data
        assert isinstance(data["sample_count"], int)
        assert data["sample_count"] >= 0
        # When no data, percentiles should be null/None
        if data["sample_count"] == 0:
            assert data.get("p50_ms") is None
            assert data.get("p95_ms") is None
            assert data.get("p99_ms") is None

    @pytest.mark.asyncio
    async def test_latency_all_window_values_accepted(self) -> None:
        """All valid time windows return 200."""
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            for window in ("1m", "5m", "15m", "1h", "24h"):
                response = await client.get(f"/api/v1/observability/latency?window={window}")
                assert response.status_code == 200, f"window={window} returned {response.status_code}"


# ---------------------------------------------------------------------------
# /tools
# ---------------------------------------------------------------------------


class TestToolMetrics:
    """Tests for GET /api/v1/observability/tools."""

    @pytest.mark.asyncio
    async def test_tools_returns_200(self) -> None:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/observability/tools")
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_tools_schema(self) -> None:
        """Response has tools list, aggregate counts, and rate in [0, 1]."""
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/observability/tools")
        data = response.json()
        assert "tools" in data
        assert isinstance(data["tools"], list)
        assert "total_calls" in data
        assert "overall_success_rate" in data
        assert 0.0 <= data["overall_success_rate"] <= 1.0


# ---------------------------------------------------------------------------
# /telemetry
# ---------------------------------------------------------------------------


class TestTelemetryMetrics:
    """Tests for GET /api/v1/observability/telemetry."""

    @pytest.mark.asyncio
    async def test_telemetry_returns_200(self) -> None:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/observability/telemetry")
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_telemetry_schema(self) -> None:
        """Response includes Redis queue depth fields."""
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/observability/telemetry")
        data = response.json()
        assert "total_events" in data
        assert "events_per_minute" in data
        assert "events_by_type" in data
        assert "events_by_severity" in data
        assert "redis_stream_length" in data
        assert "redis_pending_messages" in data
        assert isinstance(data["redis_stream_length"], int)
        assert isinstance(data["redis_pending_messages"], int)


# ---------------------------------------------------------------------------
# /infrastructure
# ---------------------------------------------------------------------------


class TestInfrastructureHealth:
    """Tests for GET /api/v1/observability/infrastructure."""

    @pytest.mark.asyncio
    async def test_infrastructure_returns_200(self) -> None:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/observability/infrastructure")
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_infrastructure_response_schema(self) -> None:
        """Response has overall_status and a components list."""
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/observability/infrastructure")
        data = response.json()
        assert "overall_status" in data
        assert data["overall_status"] in ("HEALTHY", "DEGRADED", "UNHEALTHY", "UNKNOWN")
        assert "components" in data
        assert isinstance(data["components"], list)
        assert len(data["components"]) >= 1

    @pytest.mark.asyncio
    async def test_infrastructure_components_have_name_and_status(self) -> None:
        """Every component entry has a name and a valid status."""
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/observability/infrastructure")
        components = response.json()["components"]
        for comp in components:
            assert "name" in comp
            assert "status" in comp
            assert comp["status"] in ("HEALTHY", "DEGRADED", "UNHEALTHY", "UNKNOWN")
            assert "checked_at" in comp

    @pytest.mark.asyncio
    async def test_infrastructure_has_postgresql_component(self) -> None:
        """postgresql component is always present in the response."""
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/observability/infrastructure")
        names = [c["name"] for c in response.json()["components"]]
        assert "postgresql" in names


# ---------------------------------------------------------------------------
# /health alias
# ---------------------------------------------------------------------------


class TestObservabilityHealthAlias:
    """Tests for GET /api/v1/observability/health (alias for infrastructure)."""

    @pytest.mark.asyncio
    async def test_health_alias_returns_200(self) -> None:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/observability/health")
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_health_alias_same_shape_as_infrastructure(self) -> None:
        """Both /health and /infrastructure return the same schema."""
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            infra = await client.get("/api/v1/observability/infrastructure")
            health = await client.get("/api/v1/observability/health")
        assert set(infra.json().keys()) == set(health.json().keys())


# ---------------------------------------------------------------------------
# Invalid window param
# ---------------------------------------------------------------------------


class TestInvalidWindowParam:
    """Tests that invalid ?window values are rejected consistently across endpoints."""

    @pytest.mark.asyncio
    async def test_invalid_window_on_executions(self) -> None:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/observability/executions?window=bad")
        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_invalid_window_on_latency(self) -> None:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/observability/latency?window=bad")
        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_invalid_window_on_tools(self) -> None:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/observability/tools?window=bad")
        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_invalid_window_on_telemetry(self) -> None:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/observability/telemetry?window=bad")
        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_invalid_window_on_overview(self) -> None:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/observability/overview?window=bad")
        assert response.status_code == 422


# ---------------------------------------------------------------------------
# PostgreSQL regression tests for NULL tool latencies & malformed tokens
# ---------------------------------------------------------------------------


class TestMetricsServicePostgresRegression:
    """Live PostgreSQL regression tests for MetricsService SQL aggregations."""

    @pytest.mark.asyncio
    async def test_tool_metrics_include_null_latency_calls_in_counts(
        self,
        db_session,
    ) -> None:
        """NULL-latency tool calls count toward total/success/fail without breaking AVG/P95."""
        import uuid
        from datetime import UTC, datetime

        from app.db.models.agent import Agent
        from app.db.models.execution import Execution, ToolCall
        from app.services.observability.metrics_service import MetricsService

        unique_suffix = uuid.uuid4().hex[:8]
        tool_null_only = f"null_only_{unique_suffix}"
        tool_mixed = f"mixed_{unique_suffix}"

        agent = Agent(
            name=f"test-agent-{unique_suffix}",
            type="langgraph",
            config={},
        )
        db_session.add(agent)
        await db_session.flush()

        execution = Execution(
            agent_id=agent.agent_id,
            task_id=f"task-{unique_suffix}",
            status="succeeded",
            started_at=datetime.now(UTC),
        )
        db_session.add(execution)
        await db_session.flush()

        now = datetime.now(UTC)
        db_session.add_all(
            [
                ToolCall(
                    execution_id=execution.execution_id,
                    tool_name=tool_null_only,
                    success=True,
                    latency_ms=None,
                    called_at=now,
                ),
                ToolCall(
                    execution_id=execution.execution_id,
                    tool_name=tool_null_only,
                    success=False,
                    error_message="async failure without latency",
                    latency_ms=None,
                    called_at=now,
                ),
                ToolCall(
                    execution_id=execution.execution_id,
                    tool_name=tool_mixed,
                    success=True,
                    latency_ms=None,
                    called_at=now,
                ),
                ToolCall(
                    execution_id=execution.execution_id,
                    tool_name=tool_mixed,
                    success=True,
                    latency_ms=100,
                    called_at=now,
                ),
                ToolCall(
                    execution_id=execution.execution_id,
                    tool_name=tool_mixed,
                    success=False,
                    error_message="timeout",
                    latency_ms=200,
                    called_at=now,
                ),
            ]
        )
        await db_session.flush()

        try:
            metrics = await MetricsService.get_tool_metrics(db_session, window="5m")
            by_name = {row.tool_name: row for row in metrics.tools}

            assert tool_null_only in by_name
            null_row = by_name[tool_null_only]
            assert null_row.total_calls == 2
            assert null_row.successful_calls == 1
            assert null_row.failed_calls == 1
            assert null_row.success_rate == 0.5
            assert null_row.avg_latency_ms is None
            assert null_row.p95_latency_ms is None

            assert tool_mixed in by_name
            mixed_row = by_name[tool_mixed]
            assert mixed_row.total_calls == 3
            assert mixed_row.successful_calls == 2
            assert mixed_row.failed_calls == 1
            assert mixed_row.success_rate == pytest.approx(2 / 3, abs=1e-4)
            assert mixed_row.avg_latency_ms == pytest.approx(150.0, abs=0.01)
            assert mixed_row.p95_latency_ms == pytest.approx(195.0, abs=0.01)
        finally:
            await db_session.rollback()

    @pytest.mark.asyncio
    async def test_telemetry_metrics_handles_missing_empty_and_malformed_tokens(
        self,
        db_session,
    ) -> None:
        """Malformed/missing/empty total_tokens in DB do not crash token aggregation."""
        import uuid
        from datetime import UTC, datetime

        from app.db.models.telemetry import TelemetryEvent
        from app.services.observability.metrics_service import MetricsService

        baseline = await MetricsService.get_telemetry_metrics(db_session, window="1m")
        exec_id = uuid.uuid4()
        now = datetime.now(UTC)

        db_session.add_all(
            [
                TelemetryEvent(
                    execution_id=exec_id,
                    event_type="token_count",
                    payload={"total_tokens": 150},
                    severity="info",
                    created_at=now,
                ),
                TelemetryEvent(
                    execution_id=exec_id,
                    event_type="token_count",
                    payload={},
                    severity="info",
                    created_at=now,
                ),
                TelemetryEvent(
                    execution_id=exec_id,
                    event_type="token_count",
                    payload={"total_tokens": ""},
                    severity="info",
                    created_at=now,
                ),
                TelemetryEvent(
                    execution_id=exec_id,
                    event_type="token_count",
                    payload={"total_tokens": "not_an_int"},
                    severity="warning",
                    created_at=now,
                ),
                TelemetryEvent(
                    execution_id=exec_id,
                    event_type="token_count",
                    payload={"total_tokens": -25},
                    severity="warning",
                    created_at=now,
                ),
            ]
        )
        await db_session.flush()

        try:
            updated = await MetricsService.get_telemetry_metrics(db_session, window="1m")
            assert updated.total_tokens_consumed == baseline.total_tokens_consumed + 150
            assert updated.total_events == baseline.total_events + 5
        finally:
            await db_session.rollback()

