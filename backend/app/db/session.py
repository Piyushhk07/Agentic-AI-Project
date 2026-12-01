"""Database session management with SQLAlchemy async engine and connection pooling."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.core.config import settings

engine: AsyncEngine | None = None
AsyncSessionLocal: async_sessionmaker[AsyncSession] | None = None

try:
    engine_kwargs: dict[str, Any] = {
        "pool_pre_ping": True,
        "echo": (settings.environment == "development" and settings.log_level == "DEBUG"),
    }
    if settings.environment == "test":
        # NullPool avoids connection leaks and event loop binding conflicts across pytest tests
        engine_kwargs["poolclass"] = NullPool
    else:
        engine_kwargs["pool_size"] = settings.database_pool_size
        engine_kwargs["max_overflow"] = settings.database_max_overflow
        engine_kwargs["pool_timeout"] = settings.database_pool_timeout

    engine = create_async_engine(
        settings.database_url,
        **engine_kwargs,
    )
    AsyncSessionLocal = async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autocommit=False,
        autoflush=False,
    )
except Exception:
    # Allows model definitions, schemas, and tests to import without driver installation
    engine = None
    AsyncSessionLocal = None


async def get_db() -> AsyncGenerator[AsyncSession | None, None]:
    """FastAPI dependency yielding an async database session per request, or None if uninitialized."""
    if AsyncSessionLocal is None:
        yield None
        return
    async with AsyncSessionLocal() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()
