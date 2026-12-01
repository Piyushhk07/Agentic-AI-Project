"""Test fixtures and test environment setup."""

from __future__ import annotations

import os
import sys
import uuid
from collections.abc import AsyncGenerator
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

# Ensure backend directory is in sys.path
backend_dir = Path(__file__).resolve().parent.parent
if str(backend_dir) not in sys.path:
    sys.path.insert(0, str(backend_dir))

# Ensure tests run in test environment
os.environ["ENVIRONMENT"] = "test"
os.environ["LOG_LEVEL"] = "DEBUG"


async def create_authenticated_headers(
    email: str,
    role: str,
    display_name: str | None = None,
) -> dict[str, str]:
    """Ensure a test user exists in PostgreSQL and return Bearer JWT headers."""
    from app.core.security import create_access_token, get_password_hash
    from app.db.models.user import User
    from app.db.session import AsyncSessionLocal

    if AsyncSessionLocal is None:
        raise RuntimeError("AsyncSessionLocal not initialized")

    norm_email = email.strip().lower()
    async with AsyncSessionLocal() as db:
        user = (
            await db.execute(select(User).where(func.lower(User.email) == norm_email))
        ).scalar_one_or_none()
        if user is None:
            user = User(
                user_id=uuid.uuid4(),
                email=norm_email,
                password_hash=get_password_hash("TestPassword123!"),
                display_name=display_name or f"Test {role}",
                role=role,
                account_status="active",
            )
            db.add(user)
            await db.commit()
            await db.refresh(user)
        elif user.role != role or user.account_status != "active":
            user.role = role
            user.account_status = "active"
            await db.commit()
            await db.refresh(user)

        token = create_access_token(
            user_id=user.user_id,
            email=user.email,
            role=user.role,
        )
        return {"Authorization": f"Bearer {token}"}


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


@pytest.fixture
async def admin_headers() -> dict[str, str]:
    """JWT Bearer headers for an ADMIN test user."""
    return await create_authenticated_headers("admin.test@agentic.local", "ADMIN", "Admin Test")


@pytest.fixture
async def operator_headers() -> dict[str, str]:
    """JWT Bearer headers for an OPERATOR test user."""
    return await create_authenticated_headers(
        "operator.test@agentic.local", "OPERATOR", "Operator Test"
    )


@pytest.fixture
async def reviewer_headers() -> dict[str, str]:
    """JWT Bearer headers for a REVIEWER test user."""
    return await create_authenticated_headers(
        "reviewer.test@agentic.local", "REVIEWER", "Reviewer Test"
    )


@pytest.fixture
async def viewer_headers() -> dict[str, str]:
    """JWT Bearer headers for a VIEWER test user."""
    return await create_authenticated_headers("viewer.test@agentic.local", "VIEWER", "Viewer Test")
