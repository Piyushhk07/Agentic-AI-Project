"""Test fixtures and test environment setup."""

from __future__ import annotations

import os
import sys
from collections.abc import AsyncGenerator
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

# Ensure backend directory is in sys.path
backend_dir = Path(__file__).resolve().parent.parent
if str(backend_dir) not in sys.path:
    sys.path.insert(0, str(backend_dir))

# Ensure tests run in test environment
os.environ["ENVIRONMENT"] = "test"
os.environ["LOG_LEVEL"] = "DEBUG"


@pytest.fixture
def test_settings():
    """Fixture providing initialized application settings."""
    from app.core.config import Settings
    return Settings(
        environment="test",
        database_url="postgresql+asyncpg://postgres:postgres@localhost:5432/ragplatform",
    )


@pytest.fixture
async def db_session() -> AsyncGenerator[AsyncSession, None]:
    """Provide a transactional AsyncSession for database integration tests."""
    from app.db.session import AsyncSessionLocal
    if AsyncSessionLocal is None:
        pytest.skip("Database AsyncSessionLocal not initialized")
    async with AsyncSessionLocal() as session:
        yield session


@pytest.fixture
async def async_client() -> AsyncGenerator[AsyncClient, None]:
    """Provide an AsyncClient for FastAPI API integration tests."""
    from app.main import app
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
