"""Telemetry Ingestion and Persistence Service.

Provides batch insertion of telemetry events into PostgreSQL's partitioned
telemetry_events table and querying operations.
Complies with AGENTS.md Architecture Rule #1 & #2 and Section 3.2.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.telemetry import TelemetryEvent
from app.schemas.telemetry_schemas import TelemetryEventCreate

logger = logging.getLogger(__name__)


class TelemetryIngestionService:
    """Async service managing telemetry persistence and query retrieval."""

    @staticmethod
    async def persist_events_batch(
        events: list[TelemetryEventCreate],
        db: AsyncSession,
    ) -> int:
        """Batch-insert telemetry events into PostgreSQL within a single transaction.

        Args:
            events: List of Pydantic telemetry events to persist.
            db: Async database session.

        Returns:
            The number of records committed to the database.
        """
        if not events:
            return 0

        rows = [
            {
                "event_id": event.event_id or uuid.uuid4(),
                "created_at": event.created_at or datetime.now(UTC),
                "execution_id": event.execution_id,
                "event_type": event.event_type,
                "payload": event.payload,
                "severity": event.severity,
            }
            for event in events
        ]

        stmt = (
            pg_insert(TelemetryEvent)
            .values(rows)
            .on_conflict_do_nothing(index_elements=["event_id", "created_at"])
        )
        try:
            result = await db.execute(stmt)
            await db.commit()
        except Exception:
            await db.rollback()
            raise

        inserted = int(result.rowcount or 0)
        logger.debug("Persisted %d telemetry events (received %d) to PostgreSQL", inserted, len(rows))
        return inserted

    @staticmethod
    async def get_events_by_execution(
        execution_id: uuid.UUID,
        db: AsyncSession,
        limit: int = 1000,
    ) -> list[TelemetryEvent]:
        """Retrieve all telemetry events recorded for an execution, chronologically ordered.

        Args:
            execution_id: Target execution UUID.
            db: Async database session.
            limit: Maximum number of events to return.

        Returns:
            List of TelemetryEvent model instances.
        """
        stmt = (
            select(TelemetryEvent)
            .where(TelemetryEvent.execution_id == execution_id)
            .order_by(TelemetryEvent.created_at.asc())
            .limit(limit)
        )
        result = await db.execute(stmt)
        return list(result.scalars().all())

    @staticmethod
    async def get_total_events_count(db: AsyncSession) -> int:
        """Return the aggregate count of telemetry events across all table partitions.

        Args:
            db: Async database session.

        Returns:
            Total integer count of events stored.
        """
        stmt = select(func.count()).select_from(TelemetryEvent)
        result = await db.execute(stmt)
        return int(result.scalar_one() or 0)

