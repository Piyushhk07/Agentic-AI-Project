"""Integration test verifying FastAPI application startup and health endpoint."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app


@pytest.mark.asyncio
async def test_application_startup_and_health_endpoint() -> None:
    """Verify application boots and /health endpoint responds with expected JSON schema."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/health")
        assert response.status_code == 200
        data = response.json()
        assert "status" in data
        assert "environment" in data
        assert data["environment"] == "test"
        assert "components" in data
        assert "ollama" in data["components"]
        assert data["components"]["ollama"]["status"] == "CONFIGURED"


@pytest.mark.asyncio
async def test_api_v1_health_endpoint() -> None:
    """Verify versioned /api/v1/health route is reachable."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/v1/health")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] in ("HEALTHY", "DEGRADED")

