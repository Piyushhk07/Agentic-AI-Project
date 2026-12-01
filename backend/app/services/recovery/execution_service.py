"""Controlled, Sandboxed, Approval-Bound Recovery Execution Service (Task 1.6.2.1).

Uses PostgreSQL-backed PersistentSimulatorStateStore (state_version + FOR UPDATE),
immutable RecoveryApproval records (execution & rollback), cooperative
cancellation, kill-switch checks, and execution reconciliation.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.audit import AuditLog
from app.db.models.execution import Execution
from app.db.models.recovery import RecoveryAction
from app.db.models.recovery_approval import RecoveryApproval
from app.db.models.recovery_proposal import RecoveryProposal
from app.db.models.simulator_state import SimulatorState
from app.schemas.recovery_schemas import (
    AuditEventResponse,
    DryRunPlanResponse,
    ReconciliationResponse,
    RecoveryActionDetailResponse,
    RecoveryActionExecutionResponse,
    RecoveryActionListResponse,
    RecoveryExecutionHealthResponse,
    RollbackApprovalResponse,
)
from app.services.rca.evidence_collector import sanitize_text
from app.services.recovery.execution_adapters import (
    RecoveryAdapterRegistry,
    RecoveryVerificationService,
    SimulatorSandboxState,
)
from app.services.recovery.recovery_service import compute_proposal_content_hash
from app.services.recovery.simulator_state_store import PersistentSimulatorStateStore
from app.services.recovery.strategy_catalogue import FallbackRegistry

TERMINAL_ACTION_STATES: frozenset[str] = frozenset(
    {
        "succeeded",
        "failed",
        "timed_out",
        "partially_succeeded",
        "cancelled",
        "skipped",
        "rolled_back",
        "rollback_failed",
        "requires_manual_intervention",
    }
)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class RecoveryExecutionService:
    """Orchestrates dry-run, approval-bound persistent simulator execution, and reconciliation."""

    @classmethod
    async def get_sandbox_snapshot(
        cls, execution_id: uuid.UUID, db: AsyncSession
    ) -> SimulatorSandboxState:
        row = await PersistentSimulatorStateStore.get_or_init_state(execution_id, db)
        return PersistentSimulatorStateStore.to_sandbox(row)

    @staticmethod
    async def _audit(
        db: AsyncSession,
        entity_type: str,
        entity_id: uuid.UUID,
        action: str,
        actor: str,
        prev_state: str | None,
        new_state: str,
        reason: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        db.add(
            AuditLog(
                log_id=uuid.uuid4(),
                entity_type=entity_type,
                entity_id=entity_id,
                action=action,
                actor=actor,
                details={
                    "previous_state": prev_state,
                    "new_state": new_state,
                    "reason": sanitize_text(reason, max_len=500) if reason else None,
                    "metadata": metadata or {},
                },
            )
        )

    @classmethod
    async def _validate_approved_proposal(
        cls,
        db: AsyncSession,
        proposal_id: uuid.UUID,
        actor: str,
        for_update: bool = False,
    ) -> tuple[RecoveryProposal, RecoveryApproval]:
        stmt = select(RecoveryProposal).where(RecoveryProposal.proposal_id == proposal_id)
        if for_update:
            stmt = stmt.with_for_update()
        proposal = (await db.execute(stmt)).scalar_one_or_none()
        if proposal is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Recovery proposal not found",
            )

        now = datetime.now(UTC)
        if proposal.expires_at is not None and now > _ensure_utc(proposal.expires_at):
            await cls._audit(
                db,
                "recovery_proposal",
                proposal.proposal_id,
                "invalid_approval",
                actor,
                proposal.proposal_status,
                proposal.proposal_status,
                "Proposal expired before execution",
            )
            await db.commit()
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Proposal has expired")

        if proposal.risk_level == "CRITICAL" or proposal.proposal_status == "blocked":
            await cls._audit(
                db,
                "recovery_proposal",
                proposal.proposal_id,
                "invalid_approval",
                actor,
                proposal.proposal_status,
                proposal.proposal_status,
                "CRITICAL proposals cannot be executed",
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="CRITICAL proposals are blocked from execution",
            )

        if proposal.proposal_status != "approved" or not proposal.reviewer_id:
            await cls._audit(
                db,
                "recovery_proposal",
                proposal.proposal_id,
                "invalid_approval",
                actor,
                proposal.proposal_status,
                proposal.proposal_status,
                f"Proposal status '{proposal.proposal_status}' is not approved",
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Proposal must be 'approved' before execution (status={proposal.proposal_status})",
            )

        recomputed_hash = compute_proposal_content_hash(
            strategy_id=proposal.strategy_id,
            failure_category=proposal.failure_category,
            preconditions=list(proposal.preconditions or []),
            supporting_evidence_ids=list(proposal.supporting_evidence_ids or []),
            risk_score=float(proposal.risk_score),
            risk_level=proposal.risk_level,
        )
        if recomputed_hash != proposal.content_hash:
            await cls._audit(
                db,
                "recovery_proposal",
                proposal.proposal_id,
                "invalid_approval",
                actor,
                proposal.proposal_status,
                proposal.proposal_status,
                "Proposal content_hash mismatch; approval invalidated",
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Proposal modified after approval; content_hash mismatch",
            )

        # Verify distinct immutable RecoveryApproval record
        approval = (
            await db.execute(
                select(RecoveryApproval).where(
                    RecoveryApproval.proposal_id == proposal.proposal_id,
                    RecoveryApproval.proposal_version == proposal.proposal_version,
                    RecoveryApproval.approval_type == "execution",
                    RecoveryApproval.is_valid.is_(True),
                )
            )
        ).scalar_one_or_none()
        if (
            approval is None
            or approval.approved_content_hash != proposal.content_hash
            or approval.reviewer_id != proposal.reviewer_id
        ):
            await cls._audit(
                db,
                "recovery_proposal",
                proposal.proposal_id,
                "invalid_approval",
                actor,
                proposal.proposal_status,
                proposal.proposal_status,
                "Missing or mismatched immutable RecoveryApproval record",
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Valid immutable approval record for this proposal version not found",
            )

        execution = await db.get(Execution, proposal.execution_id)
        if execution is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Target execution not found",
            )
        return proposal, approval

    @classmethod
    async def dry_run_proposal(
        cls,
        proposal_id: uuid.UUID,
        reviewer_id: str,
        db: AsyncSession,
        context: dict[str, Any] | None = None,
        fallback_registry: FallbackRegistry | None = None,
    ) -> DryRunPlanResponse:
        if not settings.recovery_dry_run_enabled:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Dry-run mode is disabled",
            )

        proposal, _approval = await cls._validate_approved_proposal(
            db, proposal_id, reviewer_id, for_update=False
        )
        adapter = RecoveryAdapterRegistry.get(proposal.strategy_id)
        reg = fallback_registry or FallbackRegistry()
        ctx = dict(context or {})

        if adapter is None:
            await cls._audit(
                db,
                "recovery_proposal",
                proposal.proposal_id,
                "dry_run",
                reviewer_id,
                proposal.proposal_status,
                proposal.proposal_status,
                f"Dry-run: strategy '{proposal.strategy_id}' is unsupported",
            )
            await db.commit()
            return DryRunPlanResponse(
                proposal_id=proposal.proposal_id,
                execution_id=proposal.execution_id,
                proposal_version=proposal.proposal_version,
                strategy_id=proposal.strategy_id,
                eligible=False,
                strategy_supported=False,
                preconditions_satisfied=False,
                planned_operation=f"Unsupported strategy '{proposal.strategy_id}' — no action would run",
                expected_impact="None",
                reversible=False,
                execution_enabled=settings.recovery_execution_enabled,
                validation_errors=[f"Strategy '{proposal.strategy_id}' has no registered simulator adapter"],
            )

        pre_ok, pre_err = adapter.check_preconditions(proposal.execution_id, ctx, reg)
        await cls._audit(
            db,
            "recovery_proposal",
            proposal.proposal_id,
            "dry_run",
            reviewer_id,
            proposal.proposal_status,
            proposal.proposal_status,
            f"Dry-run completed (preconditions_satisfied={pre_ok})",
            metadata={"strategy_id": proposal.strategy_id, "proposal_version": proposal.proposal_version},
        )
        await db.commit()

        return DryRunPlanResponse(
            proposal_id=proposal.proposal_id,
            execution_id=proposal.execution_id,
            proposal_version=proposal.proposal_version,
            strategy_id=proposal.strategy_id,
            eligible=pre_ok,
            strategy_supported=True,
            preconditions_satisfied=pre_ok,
            planned_operation=f"Sandboxed simulator adapter '{proposal.strategy_id}' on execution {proposal.execution_id}",
            expected_impact=proposal.expected_benefit,
            reversible=adapter.reversible,
            execution_enabled=settings.recovery_execution_enabled,
            validation_errors=[pre_err] if pre_err else [],
        )

    @classmethod
    async def execute_proposal(
        cls,
        proposal_id: uuid.UUID,
        reviewer_id: str,
        db: AsyncSession,
        idempotency_key: str | None = None,
        context: dict[str, Any] | None = None,
        fallback_registry: FallbackRegistry | None = None,
    ) -> RecoveryActionExecutionResponse:
        if not settings.recovery_execution_enabled:
            await cls._audit(
                db,
                "recovery_proposal",
                proposal_id,
                "invalid_approval",
                reviewer_id,
                None,
                "kill_switch_disabled",
                "Recovery execution rejected: global kill switch is disabled",
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Global recovery execution kill switch is disabled",
            )

        idem_key = idempotency_key or f"proposal:{proposal_id}:v1"
        existing_idem = (
            await db.execute(
                select(RecoveryAction).where(RecoveryAction.idempotency_key == idem_key)
            )
        ).scalar_one_or_none()
        if existing_idem is not None:
            return RecoveryActionExecutionResponse.model_validate(existing_idem)

        proposal, approval = await cls._validate_approved_proposal(
            db, proposal_id, reviewer_id, for_update=True
        )

        already_succeeded = (
            await db.execute(
                select(RecoveryAction).where(
                    RecoveryAction.proposal_id == proposal_id,
                    RecoveryAction.is_dry_run.is_(False),
                    RecoveryAction.status.in_(["succeeded", "rolled_back"]),
                )
            )
        ).scalar_one_or_none()
        if already_succeeded is not None:
            return RecoveryActionExecutionResponse.model_validate(already_succeeded)

        active = (
            await db.execute(
                select(RecoveryAction).where(
                    RecoveryAction.proposal_id == proposal_id,
                    RecoveryAction.is_dry_run.is_(False),
                    RecoveryAction.status.in_(["pending", "awaiting_approval", "queued", "running"]),
                )
            )
        ).scalar_one_or_none()
        if active is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An active recovery execution already exists for this proposal",
            )

        adapter = RecoveryAdapterRegistry.get(proposal.strategy_id)
        reg = fallback_registry or FallbackRegistry()
        ctx = dict(context or {})
        ctx["proposal_id"] = str(proposal.proposal_id)

        if adapter is None:
            action = RecoveryAction(
                action_id=uuid.uuid4(),
                execution_id=proposal.execution_id,
                proposal_id=proposal.proposal_id,
                proposal_version=proposal.proposal_version,
                approved_content_hash=proposal.content_hash,
                approval_id=approval.approval_id,
                idempotency_key=idem_key,
                attempt_number=1,
                max_attempts=1,
                strategy_type=proposal.strategy_id,
                status="skipped",
                preconditions={"supported": False},
                outcome={"reason": f"Unsupported strategy '{proposal.strategy_id}'"},
                verification_status="not_applicable",
                rollback_status="unsupported",
                is_dry_run=False,
                completed_at=datetime.now(UTC),
                approved_by=proposal.reviewer_id,
            )
            db.add(action)
            await cls._audit(
                db,
                "recovery_action",
                action.action_id,
                "execute",
                reviewer_id,
                "approved",
                "skipped",
                f"Strategy '{proposal.strategy_id}' is unsupported in simulator",
            )
            await db.commit()
            await db.refresh(action)
            return RecoveryActionExecutionResponse.model_validate(action)

        pre_ok, pre_err = adapter.check_preconditions(proposal.execution_id, ctx, reg)
        if not pre_ok:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Strategy preconditions not satisfied: {pre_err}",
            )

        max_attempts = 1 + max(0, settings.recovery_execution_max_retries)
        action = RecoveryAction(
            action_id=uuid.uuid4(),
            execution_id=proposal.execution_id,
            proposal_id=proposal.proposal_id,
            proposal_version=proposal.proposal_version,
            approved_content_hash=proposal.content_hash,
            approval_id=approval.approval_id,
            idempotency_key=idem_key,
            attempt_number=1,
            max_attempts=max_attempts,
            strategy_type=proposal.strategy_id,
            status="running",
            preconditions={"checked": True, "items": list(proposal.preconditions or [])},
            rollback_status="not_requested" if adapter.reversible else "unsupported",
            is_dry_run=False,
            approved_by=proposal.reviewer_id,
        )
        db.add(action)
        try:
            await db.flush()
        except IntegrityError:
            await db.rollback()
            existing_after = (
                await db.execute(
                    select(RecoveryAction).where(RecoveryAction.idempotency_key == idem_key)
                )
            ).scalar_one_or_none()
            if existing_after is not None:
                return RecoveryActionExecutionResponse.model_validate(existing_after)
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Concurrent recovery execution conflict",
            ) from None

        await cls._audit(
            db,
            "recovery_action",
            action.action_id,
            "execute",
            reviewer_id,
            "queued",
            "running",
            f"Started persistent sandboxed adapter '{proposal.strategy_id}'",
            metadata={"proposal_id": str(proposal.proposal_id), "proposal_version": proposal.proposal_version},
        )
        await db.commit()

        # Re-check kill switch & cooperative cancel right before adapter invocation
        await db.refresh(action)
        if not settings.recovery_execution_enabled or action.cancel_requested:
            action.status = "cancelled"
            action.completed_at = datetime.now(UTC)
            action.outcome = {"reason": "Aborted at safe boundary (kill switch or cancellation)"}
            await cls._audit(
                db, "recovery_action", action.action_id, "cancel", reviewer_id, "running", "cancelled"
            )
            await db.commit()
            await db.refresh(action)
            return RecoveryActionExecutionResponse.model_validate(action)

        # Hydrate persistent simulator state from PostgreSQL
        state_row = await PersistentSimulatorStateStore.get_or_init_state(
            proposal.execution_id, db, for_update=True
        )
        expected_ver = state_row.state_version
        prior_snapshot = PersistentSimulatorStateStore.snapshot_row(state_row)
        sandbox = PersistentSimulatorStateStore.to_sandbox(state_row)

        last_result = None
        timed_out = False
        for attempt in range(1, max_attempts + 1):
            action.attempt_number = attempt
            if not settings.recovery_execution_enabled or action.cancel_requested:
                action.status = "cancelled"
                action.completed_at = datetime.now(UTC)
                action.outcome = {"reason": "Cooperatively cancelled at attempt boundary"}
                await cls._audit(
                    db, "recovery_action", action.action_id, "cancel", reviewer_id, "running", "cancelled"
                )
                await db.commit()
                await db.refresh(action)
                return RecoveryActionExecutionResponse.model_validate(action)

            try:
                last_result = await asyncio.wait_for(
                    adapter.execute(proposal.execution_id, sandbox, ctx, reg),
                    timeout=settings.recovery_execution_timeout_seconds,
                )
                if last_result.status in ("succeeded", "requires_manual_intervention"):
                    break
                if attempt < max_attempts:
                    await cls._audit(
                        db,
                        "recovery_action",
                        action.action_id,
                        "retry",
                        reviewer_id,
                        "running",
                        "running",
                        f"Retry scheduled (attempt {attempt + 1}/{max_attempts})",
                    )
            except TimeoutError:
                timed_out = True
                await cls._audit(
                    db,
                    "recovery_action",
                    action.action_id,
                    "timeout",
                    reviewer_id,
                    "running",
                    "timed_out",
                    f"Adapter timed out after {settings.recovery_execution_timeout_seconds}s",
                )
                break

        # Guard: never overwrite a terminal state if another worker/canceller transitioned it
        final_attempt = action.attempt_number
        await db.refresh(action)
        if action.status in TERMINAL_ACTION_STATES:
            return RecoveryActionExecutionResponse.model_validate(action)
        action.attempt_number = final_attempt

        if timed_out or last_result is None:
            action.status = "timed_out"
            action.completed_at = datetime.now(UTC)
            action.outcome = {"error": "Sandboxed recovery execution timed out"}
            action.verification_status = "verified_failure"
            action.verification_details = {"reason": "Execution timed out"}
        else:
            pre_ver, post_ver = await PersistentSimulatorStateStore.commit_sandbox_mutation(
                execution_id=proposal.execution_id,
                expected_version=expected_ver,
                sandbox=sandbox,
                db=db,
            )
            action.pre_state_version = pre_ver
            action.post_state_version = post_ver
            action.prior_state = prior_snapshot
            action.outcome = last_result.outcome

            ver = RecoveryVerificationService.verify(
                proposal.strategy_id,
                proposal.execution_id,
                sandbox,
                last_result,
                ctx,
            )
            action.verification_status = ver.verification_status
            action.verification_details = {
                "verification_method": ver.verification_method,
                "expected_outcome": ver.expected_outcome,
                "actual_outcome": ver.actual_outcome,
                "supporting_evidence": ver.supporting_evidence,
                "verified_at": ver.verified_at.isoformat(),
            }
            if last_result.status == "requires_manual_intervention":
                action.status = "requires_manual_intervention"
            elif ver.verification_status == "verified_success":
                action.status = "succeeded"
            elif ver.verification_status == "inconclusive":
                action.status = "partially_succeeded"
            else:
                action.status = "failed"
            action.completed_at = datetime.now(UTC)

            await cls._audit(
                db,
                "recovery_action",
                action.action_id,
                "verify",
                "verification_service",
                "running",
                action.status,
                f"Verification={action.verification_status} (state v{pre_ver}->v{post_ver})",
                metadata=action.verification_details,
            )

        await db.commit()
        await db.refresh(action)
        return RecoveryActionExecutionResponse.model_validate(action)

    @classmethod
    async def cancel_execution(
        cls,
        action_id: uuid.UUID,
        reviewer_id: str,
        db: AsyncSession,
    ) -> RecoveryActionExecutionResponse:
        stmt = (
            select(RecoveryAction)
            .where(RecoveryAction.action_id == action_id)
            .with_for_update()
        )
        action = (await db.execute(stmt)).scalar_one_or_none()
        if action is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Recovery action not found")
        if action.status in TERMINAL_ACTION_STATES:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Cannot cancel terminal recovery action in status '{action.status}'",
            )
        prev = action.status
        action.cancel_requested = True
        if prev in ("pending", "awaiting_approval", "queued"):
            action.status = "cancelled"
            action.completed_at = datetime.now(UTC)
        await cls._audit(
            db,
            "recovery_action",
            action.action_id,
            "cancel",
            reviewer_id,
            prev,
            action.status,
            "Cancellation requested (cooperative for running, immediate for queued)",
        )
        await db.commit()
        await db.refresh(action)
        return RecoveryActionExecutionResponse.model_validate(action)

    @classmethod
    async def approve_rollback(
        cls,
        action_id: uuid.UUID,
        reviewer_id: str,
        decision_reason: str | None,
        db: AsyncSession,
    ) -> RollbackApprovalResponse:
        action = await db.get(RecoveryAction, action_id)
        if action is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Recovery action not found")
        if action.status != "succeeded":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Rollback approval requires 'succeeded' action (status={action.status})",
            )
        adapter = RecoveryAdapterRegistry.get(action.strategy_type)
        if adapter is None or not adapter.reversible:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Strategy '{action.strategy_type}' is not reversible",
            )
        if action.proposal_id is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Action has no linked proposal_id",
            )

        existing = (
            await db.execute(
                select(RecoveryApproval).where(
                    RecoveryApproval.target_action_id == action_id,
                    RecoveryApproval.approval_type == "rollback",
                    RecoveryApproval.is_valid.is_(True),
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            return RollbackApprovalResponse.model_validate(existing)

        rb_app = RecoveryApproval(
            approval_id=uuid.uuid4(),
            proposal_id=action.proposal_id,
            proposal_version=action.proposal_version or 1,
            approved_content_hash=action.approved_content_hash or "",
            approval_type="rollback",
            target_action_id=action_id,
            reviewer_id=reviewer_id,
            decision_reason=sanitize_text(decision_reason, max_len=500) if decision_reason else None,
            is_valid=True,
        )
        db.add(rb_app)
        await cls._audit(
            db,
            "recovery_action",
            action_id,
            "approve",
            reviewer_id,
            action.status,
            action.status,
            "Rollback explicitly approved by human reviewer",
            metadata={"approval_id": str(rb_app.approval_id)},
        )
        await db.commit()
        await db.refresh(rb_app)
        return RollbackApprovalResponse.model_validate(rb_app)

    @classmethod
    async def rollback_execution(
        cls,
        action_id: uuid.UUID,
        reviewer_id: str,
        reason: str | None,
        db: AsyncSession,
    ) -> RecoveryActionExecutionResponse:
        stmt = (
            select(RecoveryAction)
            .where(RecoveryAction.action_id == action_id)
            .with_for_update()
        )
        action = (await db.execute(stmt)).scalar_one_or_none()
        if action is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Recovery action not found")
        if action.rollback_status == "rolled_back":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Recovery action has already been rolled back",
            )
        if action.status != "succeeded":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Only 'succeeded' actions can be rolled back (status={action.status})",
            )

        adapter = RecoveryAdapterRegistry.get(action.strategy_type)
        if adapter is None or not adapter.reversible:
            action.rollback_status = "unsupported"
            await cls._audit(
                db,
                "recovery_action",
                action.action_id,
                "rollback",
                reviewer_id,
                action.status,
                action.status,
                f"Rollback unsupported for strategy '{action.strategy_type}'",
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Strategy '{action.strategy_type}' does not support rollback",
            )

        # Require distinct human rollback approval
        rb_approval = (
            await db.execute(
                select(RecoveryApproval).where(
                    RecoveryApproval.target_action_id == action_id,
                    RecoveryApproval.approval_type == "rollback",
                    RecoveryApproval.is_valid.is_(True),
                )
            )
        ).scalar_one_or_none()
        if rb_approval is None:
            await cls._audit(
                db,
                "recovery_action",
                action.action_id,
                "invalid_approval",
                reviewer_id,
                action.status,
                action.status,
                "Rollback rejected: missing distinct rollback approval",
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Explicit rollback approval is required before executing rollback",
            )

        # Verify current persistent simulator state matches expected post_state_version
        state_row = await PersistentSimulatorStateStore.get_or_init_state(
            action.execution_id, db, for_update=True
        )
        if action.post_state_version is not None and state_row.state_version != action.post_state_version:
            await cls._audit(
                db,
                "recovery_action",
                action.action_id,
                "rollback",
                reviewer_id,
                action.status,
                action.status,
                f"Rollback blocked: state_version conflict (expected {action.post_state_version}, actual {state_row.state_version})",
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Simulator state changed since execution (expected v{action.post_state_version}, "
                    f"actual v{state_row.state_version}); unsafe to rollback"
                ),
            )

        sandbox = PersistentSimulatorStateStore.to_sandbox(state_row)
        rb = await adapter.rollback(action.execution_id, sandbox, dict(action.prior_state or {}))
        if rb.rollback_status == "rolled_back":
            await PersistentSimulatorStateStore.commit_sandbox_mutation(
                execution_id=action.execution_id,
                expected_version=state_row.state_version,
                sandbox=sandbox,
                db=db,
            )

        action.rollback_status = rb.rollback_status
        action.rollback_details = {
            "expected_restored_state": rb.expected_restored_state,
            "actual_restored_state": rb.actual_restored_state,
            "verified": rb.verified,
            "message": rb.message,
            "rollback_approval_id": str(rb_approval.approval_id),
            "reason": sanitize_text(reason, max_len=500) if reason else None,
        }
        prev = action.status
        action.status = "rolled_back" if rb.rollback_status == "rolled_back" else "rollback_failed"
        await cls._audit(
            db,
            "recovery_action",
            action.action_id,
            "rollback",
            reviewer_id,
            prev,
            action.status,
            rb.message,
            metadata=action.rollback_details,
        )
        await db.commit()
        await db.refresh(action)
        return RecoveryActionExecutionResponse.model_validate(action)

    @classmethod
    async def reconcile_action(
        cls,
        action_id: uuid.UUID,
        actor: str,
        db: AsyncSession,
    ) -> ReconciliationResponse:
        """Reconcile an interrupted or inconsistent recovery action against SimulatorState."""
        stmt = (
            select(RecoveryAction)
            .where(RecoveryAction.action_id == action_id)
            .with_for_update()
        )
        action = (await db.execute(stmt)).scalar_one_or_none()
        if action is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Recovery action not found")

        state_row = await PersistentSimulatorStateStore.get_or_init_state(action.execution_id, db)

        if action.status == "succeeded" and action.verification_status == "verified_success":
            rec_status = "already_committed_succeeded"
            details = {"state_version": state_row.state_version, "post_state_version": action.post_state_version}
        elif action.status in ("pending", "queued") and action.pre_state_version is None:
            rec_status = "safe_to_retry"
            details = {"reason": "No state mutation committed yet"}
        elif action.status == "running" and action.post_state_version is not None:
            if state_row.state_version == action.post_state_version:
                rec_status = "already_committed_succeeded"
                action.status = "succeeded"
                action.completed_at = datetime.now(UTC)
                details = {"reconciled_from": "running", "state_version": state_row.state_version}
            else:
                rec_status = "state_conflict"
                action.status = "requires_manual_intervention"
                action.completed_at = datetime.now(UTC)
                details = {
                    "expected_post_version": action.post_state_version,
                    "actual_version": state_row.state_version,
                }
        elif action.status == "running":
            rec_status = "requires_manual_intervention"
            action.status = "requires_manual_intervention"
            action.completed_at = datetime.now(UTC)
            details = {"reason": "Interrupted in running state without post_state_version; do not blindly replay"}
        else:
            rec_status = "unknown_outcome"
            details = {"action_status": action.status, "state_version": state_row.state_version}

        action.reconciliation_status = rec_status
        action.reconciliation_details = details
        await cls._audit(
            db,
            "recovery_action",
            action.action_id,
            "reconcile",
            actor,
            action.status,
            action.status,
            f"Reconciled as '{rec_status}'",
            metadata=details,
        )
        await db.commit()
        return ReconciliationResponse(
            action_id=action.action_id,
            reconciliation_status=rec_status,
            details=details,
        )

    @classmethod
    async def list_executions(
        cls,
        db: AsyncSession,
        skip: int = 0,
        limit: int = 50,
        proposal_id: uuid.UUID | None = None,
        execution_id: uuid.UUID | None = None,
        action_status: str | None = None,
    ) -> RecoveryActionListResponse:
        filters = []
        if proposal_id is not None:
            filters.append(RecoveryAction.proposal_id == proposal_id)
        if execution_id is not None:
            filters.append(RecoveryAction.execution_id == execution_id)
        if action_status is not None:
            filters.append(RecoveryAction.status == action_status)

        total_stmt = select(func.count(RecoveryAction.action_id))
        items_stmt = select(RecoveryAction).order_by(RecoveryAction.started_at.desc())
        if filters:
            total_stmt = total_stmt.where(*filters)
            items_stmt = items_stmt.where(*filters)

        total = int((await db.execute(total_stmt)).scalar_one() or 0)
        rows = (await db.execute(items_stmt.offset(skip).limit(limit))).scalars().all()
        return RecoveryActionListResponse(
            total=total,
            skip=skip,
            limit=limit,
            items=[RecoveryActionExecutionResponse.model_validate(r) for r in rows],
        )

    @classmethod
    async def get_execution_detail(
        cls,
        action_id: uuid.UUID,
        db: AsyncSession,
    ) -> RecoveryActionDetailResponse | None:
        action = await db.get(RecoveryAction, action_id)
        if action is None:
            return None
        audit_rows = (
            await db.execute(
                select(AuditLog)
                .where(
                    AuditLog.entity_type == "recovery_action",
                    AuditLog.entity_id == action_id,
                )
                .order_by(AuditLog.created_at.asc())
            )
        ).scalars().all()
        base = RecoveryActionExecutionResponse.model_validate(action)
        return RecoveryActionDetailResponse(
            **base.model_dump(),
            audit_history=[AuditEventResponse.model_validate(a) for a in audit_rows],
        )

    @classmethod
    async def get_execution_health(
        cls,
        db: AsyncSession | None,
    ) -> RecoveryExecutionHealthResponse:
        active_cnt = queued_cnt = interrupted_cnt = timed_out_cnt = backlog_cnt = retries_sum = 0
        state_healthy = False
        if db is not None:
            try:
                await db.execute(select(func.count(SimulatorState.execution_id)))
                state_healthy = True
            except Exception:
                state_healthy = False

            active_cnt = int(
                (
                    await db.execute(
                        select(func.count(RecoveryAction.action_id)).where(
                            RecoveryAction.status == "running"
                        )
                    )
                ).scalar_one()
                or 0
            )
            queued_cnt = int(
                (
                    await db.execute(
                        select(func.count(RecoveryAction.action_id)).where(
                            RecoveryAction.status.in_(["pending", "queued"])
                        )
                    )
                ).scalar_one()
                or 0
            )
            interrupted_cnt = int(
                (
                    await db.execute(
                        select(func.count(RecoveryAction.action_id)).where(
                            RecoveryAction.status == "requires_manual_intervention"
                        )
                    )
                ).scalar_one()
                or 0
            )
            timed_out_cnt = int(
                (
                    await db.execute(
                        select(func.count(RecoveryAction.action_id)).where(
                            RecoveryAction.status == "timed_out"
                        )
                    )
                ).scalar_one()
                or 0
            )
            backlog_cnt = int(
                (
                    await db.execute(
                        select(func.count(RecoveryAction.action_id)).where(
                            RecoveryAction.status.in_(["running", "timed_out"]),
                            RecoveryAction.reconciliation_status.is_(None),
                        )
                    )
                ).scalar_one()
                or 0
            )
            retries_sum = int(
                (
                    await db.execute(
                        select(func.coalesce(func.sum(RecoveryAction.attempt_number - 1), 0))
                    )
                ).scalar_one()
                or 0
            )

        return RecoveryExecutionHealthResponse(
            execution_enabled=settings.recovery_execution_enabled,
            dry_run_enabled=settings.recovery_dry_run_enabled,
            autonomous_execution_enabled=False,
            persistent_state_healthy=state_healthy,
            registered_adapters=RecoveryAdapterRegistry.registered_strategies(),
            active_executions=active_cnt,
            queued_executions=queued_cnt,
            interrupted_executions=interrupted_cnt,
            timed_out_executions=timed_out_cnt,
            reconciliation_backlog=backlog_cnt,
            total_retries=retries_sum,
            worker_healthy=True,
        )
