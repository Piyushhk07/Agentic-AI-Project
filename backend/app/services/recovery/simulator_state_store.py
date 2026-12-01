"""PostgreSQL-backed Persistent Simulator State Store (Task 1.6.2.1).

Replaces process-local state with transactional, version-checked PostgreSQL
persistence (``simulator_states``), using ``SELECT ... FOR UPDATE`` and
optimistic ``state_version`` verification to prevent conflicting overwrites.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.simulator_mutation import SimulatorMutation
from app.db.models.simulator_state import SimulatorState
from app.services.recovery.execution_adapters import SimulatorSandboxState


def _prune_expired(state: SimulatorState, now: datetime) -> bool:
    """Prune expired cooldowns and tool suspensions; returns True if modified."""
    changed = False
    cooldowns = dict(state.cooldowns or {})
    if cooldowns and cooldowns.get("expires_at"):
        exp = datetime.fromisoformat(str(cooldowns["expires_at"]))
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=UTC)
        if now >= exp:
            state.cooldowns = {}
            changed = True

    susp = dict(state.suspended_tools or {})
    if susp:
        active_susp = {}
        for tool_name, exp_iso in susp.items():
            exp = datetime.fromisoformat(str(exp_iso))
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=UTC)
            if now < exp:
                active_susp[tool_name] = exp_iso
            else:
                changed = True
        if changed:
            state.suspended_tools = active_susp
    return changed


class PersistentSimulatorStateStore:
    """Transactional, versioned PostgreSQL store for SimulatorSandboxState."""

    @staticmethod
    async def get_or_init_state(
        execution_id: uuid.UUID,
        db: AsyncSession,
        for_update: bool = False,
    ) -> SimulatorState:
        """Idempotently initialize and fetch SimulatorState for *execution_id*."""
        stmt = (
            pg_insert(SimulatorState)
            .values(execution_id=execution_id, state_version=1)
            .on_conflict_do_nothing(index_elements=["execution_id"])
        )
        await db.execute(stmt)
        await db.flush()

        q = select(SimulatorState).where(SimulatorState.execution_id == execution_id)
        if for_update:
            q = q.with_for_update()
        row = (await db.execute(q)).scalar_one()
        if _prune_expired(row, datetime.now(UTC)):
            await db.flush()
        return row

    @staticmethod
    def to_sandbox(row: SimulatorState) -> SimulatorSandboxState:
        """Hydrate a SimulatorSandboxState from a persisted SimulatorState row."""
        eid = str(row.execution_id)
        sandbox = SimulatorSandboxState()
        if row.tool_timeouts_ms:
            sandbox.tool_timeouts_ms[eid] = dict(row.tool_timeouts_ms)
        if row.cooldowns:
            sandbox.cooldowns[eid] = dict(row.cooldowns)
        if row.fallback_selections:
            sandbox.fallback_selections[eid] = dict(row.fallback_selections)
        if row.suspended_tools:
            sandbox.suspended_tools[eid] = {
                k: datetime.fromisoformat(str(v)) for k, v in row.suspended_tools.items()
            }
        if row.manual_investigations:
            sandbox.manual_investigations[eid] = list(row.manual_investigations)
        if row.retry_outcomes:
            sandbox.retry_outcomes[eid] = dict(row.retry_outcomes)
        return sandbox

    @staticmethod
    def snapshot_row(row: SimulatorState) -> dict[str, Any]:
        """Return a JSON-serializable snapshot for prior_state / rollback."""
        return {
            "state_version": row.state_version,
            "tool_timeouts_ms": dict(row.tool_timeouts_ms or {}),
            "cooldowns": dict(row.cooldowns or {}),
            "fallback_selections": dict(row.fallback_selections or {}),
            "suspended_tools": dict(row.suspended_tools or {}),
        }

    @classmethod
    async def commit_sandbox_mutation(
        cls,
        execution_id: uuid.UUID,
        expected_version: int,
        sandbox: SimulatorSandboxState,
        db: AsyncSession,
    ) -> tuple[int, int]:
        """Persist sandbox changes with optimistic version check and row lock.

        Raises ``409 Conflict`` if another worker already incremented ``state_version``.
        Returns ``(pre_version, post_version)``.
        """
        row = await cls.get_or_init_state(execution_id, db, for_update=True)
        if row.state_version != expected_version:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Simulator state version conflict: expected {expected_version}, "
                    f"actual {row.state_version}"
                ),
            )

        eid = str(execution_id)
        pre_ver = row.state_version
        cd = dict(sandbox.cooldowns.get(eid, {}))
        if cd and "cooldown_seconds" in cd and "expires_at" not in cd:
            from datetime import timedelta

            cd["expires_at"] = (
                datetime.now(UTC) + timedelta(seconds=int(cd["cooldown_seconds"]))
            ).isoformat()

        row.tool_timeouts_ms = dict(sandbox.tool_timeouts_ms.get(eid, {}))
        row.cooldowns = cd
        row.fallback_selections = dict(sandbox.fallback_selections.get(eid, {}))
        row.suspended_tools = {
            k: v.isoformat() for k, v in sandbox.suspended_tools.get(eid, {}).items()
        }
        row.manual_investigations = list(sandbox.manual_investigations.get(eid, []))
        row.retry_outcomes = dict(sandbox.retry_outcomes.get(eid, {}))
        row.state_version = pre_ver + 1
        await db.flush()
        return pre_ver, row.state_version

    @classmethod
    async def commit_mutation_with_ledger(
        cls,
        *,
        execution_id: uuid.UUID,
        expected_version: int,
        sandbox: SimulatorSandboxState,
        recovery_action_id: uuid.UUID,
        attempt_id: uuid.UUID,
        proposal_id: uuid.UUID,
        proposal_version: int,
        approved_content_hash: str,
        idempotency_key: str,
        mutation_type: str,
        target_resource: str,
        db: AsyncSession,
        reversed_mutation_id: uuid.UUID | None = None,
    ) -> tuple[SimulatorMutation, bool]:
        """Atomically update SimulatorState, increment state_version, and write SimulatorMutation.

        Executes inside the caller's PostgreSQL transaction so state mutation and
        ledger persistence commit or roll back together. Returns ``(mutation, was_duplicate)``.
        """
        existing_res = await db.execute(
            select(SimulatorMutation).where(SimulatorMutation.idempotency_key == idempotency_key)
        )
        existing = existing_res.scalar_one_or_none()
        if existing is not None:
            if existing.mutation_status in ("committed", "reversed"):
                return existing, True
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Mutation idempotency_key '{idempotency_key}' already exists "
                    f"with status '{existing.mutation_status}'"
                ),
            )

        row = await cls.get_or_init_state(execution_id, db, for_update=True)
        if row.state_version != expected_version:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Simulator state version conflict: expected {expected_version}, "
                    f"actual {row.state_version}"
                ),
            )

        prior_snapshot = cls.snapshot_row(row)
        eid = str(execution_id)
        pre_ver = row.state_version
        cd = dict(sandbox.cooldowns.get(eid, {}))
        if cd and "cooldown_seconds" in cd and "expires_at" not in cd:
            from datetime import timedelta

            cd["expires_at"] = (
                datetime.now(UTC) + timedelta(seconds=int(cd["cooldown_seconds"]))
            ).isoformat()

        row.tool_timeouts_ms = dict(sandbox.tool_timeouts_ms.get(eid, {}))
        row.cooldowns = cd
        row.fallback_selections = dict(sandbox.fallback_selections.get(eid, {}))
        row.suspended_tools = {
            k: v.isoformat() for k, v in sandbox.suspended_tools.get(eid, {}).items()
        }
        row.manual_investigations = list(sandbox.manual_investigations.get(eid, []))
        row.retry_outcomes = dict(sandbox.retry_outcomes.get(eid, {}))
        row.state_version = pre_ver + 1
        resulting_snapshot = cls.snapshot_row(row)

        now = datetime.now(UTC)
        mutation = SimulatorMutation(
            recovery_action_id=recovery_action_id,
            attempt_id=attempt_id,
            proposal_id=proposal_id,
            proposal_version=proposal_version,
            approved_content_hash=approved_content_hash,
            idempotency_key=idempotency_key,
            simulator_execution_id=execution_id,
            mutation_type=mutation_type,
            target_resource=target_resource,
            pre_state_version=pre_ver,
            post_state_version=row.state_version,
            prior_state=prior_snapshot,
            resulting_state=resulting_snapshot,
            mutation_status="committed",
            committed_at=now,
        )
        db.add(mutation)
        await db.flush()

        if reversed_mutation_id is not None:
            orig_res = await db.execute(
                select(SimulatorMutation)
                .where(SimulatorMutation.mutation_id == reversed_mutation_id)
                .with_for_update()
            )
            orig = orig_res.scalar_one_or_none()
            if orig is not None:
                orig.mutation_status = "reversed"
                orig.reversed_by_mutation_id = mutation.mutation_id
                orig.reversed_at = now
                await db.flush()

        return mutation, False

    @classmethod
    async def restore_from_snapshot_with_ledger(
        cls,
        *,
        execution_id: uuid.UUID,
        expected_version: int,
        prior_snapshot: dict[str, Any],
        recovery_action_id: uuid.UUID,
        attempt_id: uuid.UUID,
        proposal_id: uuid.UUID,
        proposal_version: int,
        approved_content_hash: str,
        idempotency_key: str,
        target_resource: str,
        reversed_mutation_id: uuid.UUID | None,
        db: AsyncSession,
    ) -> tuple[SimulatorMutation, bool]:
        """Atomically restore SimulatorState from prior_snapshot and record rollback ledger."""
        sandbox = SimulatorSandboxState()
        eid = str(execution_id)
        sandbox.tool_timeouts_ms[eid] = dict(prior_snapshot.get("tool_timeouts_ms") or {})
        if prior_snapshot.get("cooldowns"):
            sandbox.cooldowns[eid] = dict(prior_snapshot["cooldowns"])
        sandbox.fallback_selections[eid] = dict(prior_snapshot.get("fallback_selections") or {})
        sandbox.suspended_tools[eid] = {
            k: datetime.fromisoformat(str(v))
            for k, v in (prior_snapshot.get("suspended_tools") or {}).items()
        }
        return await cls.commit_mutation_with_ledger(
            execution_id=execution_id,
            expected_version=expected_version,
            sandbox=sandbox,
            recovery_action_id=recovery_action_id,
            attempt_id=attempt_id,
            proposal_id=proposal_id,
            proposal_version=proposal_version,
            approved_content_hash=approved_content_hash,
            idempotency_key=idempotency_key,
            mutation_type="rollback_restore",
            target_resource=target_resource,
            db=db,
            reversed_mutation_id=reversed_mutation_id,
        )
