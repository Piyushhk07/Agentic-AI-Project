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
from app.db.models.recovery_attempt import RecoveryExecutionAttempt
from app.db.models.recovery_proposal import RecoveryProposal
from app.db.models.simulator_mutation import SimulatorMutation
from app.db.models.simulator_state import SimulatorState
from app.schemas.recovery_schemas import (
    AuditEventResponse,
    AuditLogListResponse,
    DryRunPlanResponse,
    ReconciliationResponse,
    RecoveryActionDetailResponse,
    RecoveryActionExecutionResponse,
    RecoveryActionListResponse,
    RecoveryExecutionHealthResponse,
    RollbackApprovalResponse,
    SimulatorMutationListResponse,
    SimulatorMutationSummaryResponse,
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
                validation_errors=[
                    f"Strategy '{proposal.strategy_id}' has no registered simulator adapter"
                ],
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
            metadata={
                "strategy_id": proposal.strategy_id,
                "proposal_version": proposal.proposal_version,
            },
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
        crash_point: str | None = None,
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
                    RecoveryAction.status.in_(
                        ["pending", "awaiting_approval", "queued", "running"]
                    ),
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
            metadata={
                "proposal_id": str(proposal.proposal_id),
                "proposal_version": proposal.proposal_version,
            },
        )
        await db.commit()

        # Re-check kill switch & cooperative cancel right before adapter invocation
        await db.refresh(action)
        if not settings.recovery_execution_enabled or action.cancel_requested:
            action.status = "cancelled"
            action.completed_at = datetime.now(UTC)
            action.outcome = {"reason": "Aborted at safe boundary (kill switch or cancellation)"}
            await cls._audit(
                db,
                "recovery_action",
                action.action_id,
                "cancel",
                reviewer_id,
                "running",
                "cancelled",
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
        active_attempt_row: RecoveryExecutionAttempt | None = None
        for attempt in range(1, max_attempts + 1):
            action.attempt_number = attempt
            attempt_row = RecoveryExecutionAttempt(
                attempt_id=uuid.uuid4(),
                recovery_action_id=action.action_id,
                attempt_number=attempt,
                idempotency_key=f"{idem_key}:attempt:{attempt}",
                attempt_status="started",
            )
            db.add(attempt_row)
            await db.commit()
            active_attempt_row = attempt_row

            if crash_point == "before_mutation":
                raise RuntimeError("Simulated crash at point A: before_mutation")

            await db.refresh(action)
            if not settings.recovery_execution_enabled or action.cancel_requested:
                attempt_row.attempt_status = "cancelled"
                attempt_row.completed_at = datetime.now(UTC)
                action.status = "cancelled"
                action.completed_at = datetime.now(UTC)
                action.outcome = {"reason": "Cooperatively cancelled at attempt boundary"}
                await cls._audit(
                    db,
                    "recovery_action",
                    action.action_id,
                    "cancel",
                    reviewer_id,
                    "running",
                    "cancelled",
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
                attempt_row.attempt_status = "failed"
                attempt_row.error_details = str(
                    last_result.outcome.get("error") or last_result.status
                )
                attempt_row.completed_at = datetime.now(UTC)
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
                await db.commit()
            except TimeoutError:
                timed_out = True
                attempt_row.attempt_status = "timed_out"
                attempt_row.error_details = (
                    f"Adapter timed out after {settings.recovery_execution_timeout_seconds}s"
                )
                attempt_row.completed_at = datetime.now(UTC)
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
        elif last_result.status == "failed" and active_attempt_row is not None:
            active_attempt_row.attempt_status = "failed"
            active_attempt_row.error_details = str(
                last_result.outcome.get("error") or "Adapter execution failed"
            )
            active_attempt_row.completed_at = datetime.now(UTC)
            action.status = "failed"
            action.completed_at = datetime.now(UTC)
            action.outcome = dict(last_result.outcome or {"error": "Adapter execution failed"})
            action.verification_status = "verified_failure"
            action.verification_details = {"reason": "Adapter execution failed; no state mutated"}
        elif active_attempt_row is not None:
            # Check pre-commit cancellation before mutating persistent state
            if not settings.recovery_execution_enabled or action.cancel_requested:
                active_attempt_row.attempt_status = "cancelled"
                active_attempt_row.completed_at = datetime.now(UTC)
                action.status = "cancelled"
                action.completed_at = datetime.now(UTC)
                action.outcome = {"reason": "Cancelled before state mutation commit"}
                await cls._audit(
                    db,
                    "recovery_action",
                    action.action_id,
                    "cancel",
                    reviewer_id,
                    "running",
                    "cancelled",
                )
                await db.commit()
                await db.refresh(action)
                return RecoveryActionExecutionResponse.model_validate(action)

            mutation_idempotency = f"mut:{idem_key}"
            (
                mutation,
                was_duplicate,
            ) = await PersistentSimulatorStateStore.commit_mutation_with_ledger(
                execution_id=proposal.execution_id,
                expected_version=expected_ver,
                sandbox=sandbox,
                recovery_action_id=action.action_id,
                attempt_id=active_attempt_row.attempt_id,
                proposal_id=proposal.proposal_id,
                proposal_version=proposal.proposal_version,
                approved_content_hash=proposal.content_hash,
                idempotency_key=mutation_idempotency,
                mutation_type=proposal.strategy_id,
                target_resource=f"execution:{proposal.execution_id}",
                db=db,
            )
            if crash_point == "before_commit":
                raise RuntimeError("Simulated crash at point B: before_commit")

            pre_ver = mutation.pre_state_version
            post_ver = mutation.post_state_version
            active_attempt_row.mutation_id = mutation.mutation_id
            action.pre_state_version = pre_ver
            action.post_state_version = post_ver
            action.prior_state = prior_snapshot
            action.outcome = {
                **dict(last_result.outcome or {}),
                "mutation_id": str(mutation.mutation_id),
                "duplicate_mutation_prevented": was_duplicate,
            }
            # Commit state + ledger atomically before verification so post-commit crashes preserve them
            await db.commit()

            if crash_point == "after_commit_before_verify":
                raise RuntimeError("Simulated crash at point C: after_commit_before_verify")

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
                "mutation_id": str(mutation.mutation_id),
            }
            await db.commit()

            if crash_point == "after_verify_before_complete":
                raise RuntimeError("Simulated crash at point D: after_verify_before_complete")

            # Post-commit: even if cancel_requested arrived after commit, preserve committed mutation
            await db.refresh(action)
            if last_result.status == "requires_manual_intervention":
                action.status = "requires_manual_intervention"
            elif ver.verification_status == "verified_success":
                action.status = "succeeded"
            elif ver.verification_status == "inconclusive":
                action.status = "partially_succeeded"
            else:
                action.status = "failed"
            active_attempt_row.attempt_status = (
                "succeeded" if action.status in ("succeeded", "partially_succeeded") else "failed"
            )
            active_attempt_row.completed_at = datetime.now(UTC)
            action.completed_at = datetime.now(UTC)
            if action.cancel_requested:
                action.outcome["post_commit_cancel_note"] = (
                    "Cancellation requested after durable mutation commit; committed state preserved"
                )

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
        stmt = select(RecoveryAction).where(RecoveryAction.action_id == action_id).with_for_update()
        action = (await db.execute(stmt)).scalar_one_or_none()
        if action is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Recovery action not found"
            )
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
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Recovery action not found"
            )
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
            decision_reason=sanitize_text(decision_reason, max_len=500)
            if decision_reason
            else None,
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
        crash_point: str | None = None,
    ) -> RecoveryActionExecutionResponse:
        stmt = select(RecoveryAction).where(RecoveryAction.action_id == action_id).with_for_update()
        action = (await db.execute(stmt)).scalar_one_or_none()
        if action is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Recovery action not found"
            )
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
        if (
            action.post_state_version is not None
            and state_row.state_version != action.post_state_version
        ):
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

        orig_mutation = (
            await db.execute(
                select(SimulatorMutation)
                .where(
                    SimulatorMutation.recovery_action_id == action.action_id,
                    SimulatorMutation.mutation_type != "rollback_restore",
                    SimulatorMutation.mutation_status == "committed",
                )
                .order_by(SimulatorMutation.created_at.desc())
            )
        ).scalar_one_or_none()

        max_attempt_num = int(
            (
                await db.execute(
                    select(
                        func.coalesce(func.max(RecoveryExecutionAttempt.attempt_number), 0)
                    ).where(RecoveryExecutionAttempt.recovery_action_id == action.action_id)
                )
            ).scalar_one()
            or 0
        )
        rb_attempt_num = max_attempt_num + 1
        rb_attempt = RecoveryExecutionAttempt(
            attempt_id=uuid.uuid4(),
            recovery_action_id=action.action_id,
            attempt_number=rb_attempt_num,
            idempotency_key=f"rollback:{action.action_id}:attempt:{rb_attempt_num}",
            attempt_status="started",
        )
        db.add(rb_attempt)
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Concurrent rollback already in progress",
            ) from None

        sandbox = PersistentSimulatorStateStore.to_sandbox(state_row)
        rb = await adapter.rollback(action.execution_id, sandbox, dict(action.prior_state or {}))
        rb_mutation_id: str | None = None
        if rb.rollback_status == "rolled_back":
            try:
                rb_mut, _dup = await PersistentSimulatorStateStore.commit_mutation_with_ledger(
                    execution_id=action.execution_id,
                    expected_version=state_row.state_version,
                    sandbox=sandbox,
                    recovery_action_id=action.action_id,
                    attempt_id=rb_attempt.attempt_id,
                    proposal_id=action.proposal_id,
                    proposal_version=action.proposal_version or 1,
                    approved_content_hash=action.approved_content_hash or "",
                    idempotency_key=f"mut:rollback:{action.action_id}",
                    mutation_type="rollback_restore",
                    target_resource=f"execution:{action.execution_id}",
                    db=db,
                    reversed_mutation_id=orig_mutation.mutation_id if orig_mutation else None,
                )
            except IntegrityError:
                await db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Concurrent rollback mutation already committed",
                ) from None
            if _dup:
                await db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Recovery action has already been rolled back",
                )
            if crash_point == "during_rollback_before_commit":
                raise RuntimeError("Simulated crash at point E: during_rollback_before_commit")

            rb_mutation_id = str(rb_mut.mutation_id)
            rb_attempt.mutation_id = rb_mut.mutation_id
            rb_attempt.attempt_status = "succeeded"
            rb_attempt.completed_at = datetime.now(UTC)
            await db.commit()

            if crash_point == "after_rollback_commit_before_action":
                raise RuntimeError(
                    "Simulated crash at point E2: after_rollback_commit_before_action"
                )
        else:
            rb_attempt.attempt_status = "failed"
            rb_attempt.error_details = rb.message
            rb_attempt.completed_at = datetime.now(UTC)

        action.rollback_status = rb.rollback_status
        action.rollback_details = {
            "expected_restored_state": rb.expected_restored_state,
            "actual_restored_state": rb.actual_restored_state,
            "verified": rb.verified,
            "message": rb.message,
            "rollback_approval_id": str(rb_approval.approval_id),
            "rollback_mutation_id": rb_mutation_id,
            "reversed_mutation_id": str(orig_mutation.mutation_id) if orig_mutation else None,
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
        stmt = select(RecoveryAction).where(RecoveryAction.action_id == action_id).with_for_update()
        action = (await db.execute(stmt)).scalar_one_or_none()
        if action is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Recovery action not found"
            )

        state_row = await PersistentSimulatorStateStore.get_or_init_state(action.execution_id, db)
        mutations = (
            (
                await db.execute(
                    select(SimulatorMutation)
                    .where(SimulatorMutation.recovery_action_id == action.action_id)
                    .order_by(SimulatorMutation.created_at.desc())
                )
            )
            .scalars()
            .all()
        )
        latest_attempt = (
            (
                await db.execute(
                    select(RecoveryExecutionAttempt)
                    .where(RecoveryExecutionAttempt.recovery_action_id == action.action_id)
                    .order_by(RecoveryExecutionAttempt.attempt_number.desc())
                    .limit(1)
                )
            )
            .scalars()
            .first()
        )

        rollback_mut = next(
            (m for m in mutations if m.mutation_type == "rollback_restore"),
            None,
        )
        orig_mut = next(
            (m for m in mutations if m.mutation_type != "rollback_restore"),
            None,
        )

        if rollback_mut is not None and rollback_mut.mutation_status == "committed":
            if action.status != "rolled_back":
                action.status = "rolled_back"
                action.rollback_status = "rolled_back"
                action.completed_at = action.completed_at or datetime.now(UTC)
                if latest_attempt is not None and latest_attempt.attempt_status == "started":
                    latest_attempt.attempt_status = "succeeded"
                    latest_attempt.mutation_id = rollback_mut.mutation_id
                    latest_attempt.completed_at = datetime.now(UTC)
            rec_status = "already_reversed"
            details: dict[str, Any] = {
                "rollback_mutation_id": str(rollback_mut.mutation_id),
                "reversed_mutation_id": str(orig_mut.mutation_id) if orig_mut else None,
                "state_version": state_row.state_version,
            }
        elif orig_mut is not None and orig_mut.mutation_status == "committed":
            if state_row.state_version != orig_mut.post_state_version:
                rec_status = "state_conflict"
                action.status = "requires_manual_intervention"
                action.completed_at = datetime.now(UTC)
                details = {
                    "mutation_id": str(orig_mut.mutation_id),
                    "expected_post_version": orig_mut.post_state_version,
                    "actual_version": state_row.state_version,
                }
            elif action.verification_status is None or action.verification_status == "pending":
                rec_status = "verification_pending"
                action.pre_state_version = orig_mut.pre_state_version
                action.post_state_version = orig_mut.post_state_version
                action.prior_state = orig_mut.prior_state
                if latest_attempt is not None:
                    latest_attempt.mutation_id = orig_mut.mutation_id
                details = {
                    "mutation_id": str(orig_mut.mutation_id),
                    "state_version": state_row.state_version,
                    "reason": "Mutation committed in ledger; verification pending",
                }
            else:
                if action.status == "running":
                    if action.verification_status == "verified_success":
                        action.status = "succeeded"
                    elif action.verification_status == "inconclusive":
                        action.status = "partially_succeeded"
                    else:
                        action.status = "failed"
                    action.completed_at = datetime.now(UTC)
                    if latest_attempt is not None and latest_attempt.attempt_status == "started":
                        latest_attempt.attempt_status = (
                            "succeeded"
                            if action.status in ("succeeded", "partially_succeeded")
                            else "failed"
                        )
                        latest_attempt.mutation_id = orig_mut.mutation_id
                        latest_attempt.completed_at = datetime.now(UTC)
                rec_status = (
                    "already_committed_succeeded"
                    if action.status == "succeeded"
                    else "requires_manual_intervention"
                )
                details = {
                    "mutation_id": str(orig_mut.mutation_id),
                    "state_version": state_row.state_version,
                    "post_state_version": orig_mut.post_state_version,
                }
        elif orig_mut is not None and orig_mut.mutation_status == "unknown_outcome":
            rec_status = "unknown_outcome"
            action.status = "requires_manual_intervention"
            action.completed_at = datetime.now(UTC)
            details = {
                "mutation_id": str(orig_mut.mutation_id),
                "mutation_status": orig_mut.mutation_status,
            }
        elif action.status in ("pending", "queued") or (
            action.status == "running"
            and latest_attempt is not None
            and action.post_state_version is None
            and orig_mut is None
        ):
            rec_status = "safe_to_retry"
            if latest_attempt is not None and latest_attempt.attempt_status == "started":
                latest_attempt.attempt_status = "failed"
                latest_attempt.completed_at = datetime.now(UTC)
            details = {
                "reason": "No committed mutation in ledger; safe to retry",
                "state_version": state_row.state_version,
            }
        else:
            rec_status = "requires_manual_intervention"
            action.status = "requires_manual_intervention"
            action.completed_at = datetime.now(UTC)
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
            (
                await db.execute(
                    select(AuditLog)
                    .where(
                        AuditLog.entity_type == "recovery_action",
                        AuditLog.entity_id == action_id,
                    )
                    .order_by(AuditLog.created_at.asc())
                )
            )
            .scalars()
            .all()
        )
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
        total_mut = committed_mut = failed_mut = reversed_mut = unknown_mut = 0
        dup_mut = awaiting_ver_mut = rb_conflicts = 0
        succ_wf = fail_wf = ver_fail = 0
        state_healthy = False
        ledger_healthy = False
        if db is not None:
            try:
                await db.execute(select(func.count(SimulatorState.execution_id)))
                state_healthy = True
            except Exception:
                state_healthy = False

            try:
                total_mut = int(
                    (
                        await db.execute(select(func.count(SimulatorMutation.mutation_id)))
                    ).scalar_one()
                    or 0
                )
                ledger_healthy = True
            except Exception:
                ledger_healthy = False

            if ledger_healthy:
                committed_mut = int(
                    (
                        await db.execute(
                            select(func.count(SimulatorMutation.mutation_id)).where(
                                SimulatorMutation.mutation_status == "committed"
                            )
                        )
                    ).scalar_one()
                    or 0
                )
                failed_mut = int(
                    (
                        await db.execute(
                            select(func.count(SimulatorMutation.mutation_id)).where(
                                SimulatorMutation.mutation_status == "failed"
                            )
                        )
                    ).scalar_one()
                    or 0
                )
                reversed_mut = int(
                    (
                        await db.execute(
                            select(func.count(SimulatorMutation.mutation_id)).where(
                                SimulatorMutation.mutation_status == "reversed"
                            )
                        )
                    ).scalar_one()
                    or 0
                )
                unknown_mut = int(
                    (
                        await db.execute(
                            select(func.count(SimulatorMutation.mutation_id)).where(
                                SimulatorMutation.mutation_status == "unknown_outcome"
                            )
                        )
                    ).scalar_one()
                    or 0
                )
                awaiting_ver_mut = int(
                    (
                        await db.execute(
                            select(func.count(SimulatorMutation.mutation_id))
                            .join(
                                RecoveryAction,
                                RecoveryAction.action_id == SimulatorMutation.recovery_action_id,
                            )
                            .where(
                                SimulatorMutation.mutation_status == "committed",
                                SimulatorMutation.mutation_type != "rollback_restore",
                                RecoveryAction.verification_status.is_(None),
                            )
                        )
                    ).scalar_one()
                    or 0
                )
                rb_conflicts = int(
                    (
                        await db.execute(
                            select(func.count(RecoveryAction.action_id)).where(
                                RecoveryAction.status == "rollback_failed"
                            )
                        )
                    ).scalar_one()
                    or 0
                )
                dup_mut = int(
                    (
                        await db.execute(
                            select(func.count(RecoveryAction.action_id)).where(
                                RecoveryAction.reconciliation_status
                                == "already_committed_succeeded"
                            )
                        )
                    ).scalar_one()
                    or 0
                )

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
            succ_wf = int(
                (
                    await db.execute(
                        select(func.count(RecoveryAction.action_id)).where(
                            RecoveryAction.status.in_(["succeeded", "rolled_back"])
                        )
                    )
                ).scalar_one()
                or 0
            )
            fail_wf = int(
                (
                    await db.execute(
                        select(func.count(RecoveryAction.action_id)).where(
                            RecoveryAction.status.in_(["failed", "timed_out", "rollback_failed"])
                        )
                    )
                ).scalar_one()
                or 0
            )
            ver_fail = int(
                (
                    await db.execute(
                        select(func.count(RecoveryAction.action_id)).where(
                            RecoveryAction.verification_status == "verified_failure"
                        )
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
            total_mutations=total_mut,
            committed_mutations=committed_mut,
            failed_mutations=failed_mut,
            reversed_mutations=reversed_mut,
            unknown_outcome_mutations=unknown_mut,
            duplicate_mutation_attempts=dup_mut,
            mutations_awaiting_verification=awaiting_ver_mut,
            rollback_conflicts=rb_conflicts,
            successful_workflows=succ_wf,
            failed_workflows=fail_wf,
            verification_failures=ver_fail,
            mutation_ledger_healthy=ledger_healthy,
            worker_healthy=True,
        )

    @classmethod
    async def list_mutations(
        cls,
        db: AsyncSession,
        skip: int = 0,
        limit: int = 50,
        recovery_action_id: uuid.UUID | None = None,
        execution_id: uuid.UUID | None = None,
        mutation_status: str | None = None,
    ) -> SimulatorMutationListResponse:
        """List durable simulator mutation ledger summaries (without full state snapshots)."""
        filters = []
        if recovery_action_id is not None:
            filters.append(SimulatorMutation.recovery_action_id == recovery_action_id)
        if execution_id is not None:
            filters.append(SimulatorMutation.simulator_execution_id == execution_id)
        if mutation_status is not None:
            filters.append(SimulatorMutation.mutation_status == mutation_status)

        total_stmt = select(func.count(SimulatorMutation.mutation_id))
        items_stmt = select(SimulatorMutation).order_by(SimulatorMutation.created_at.desc())
        if filters:
            total_stmt = total_stmt.where(*filters)
            items_stmt = items_stmt.where(*filters)

        total = int((await db.execute(total_stmt)).scalar_one() or 0)
        rows = (await db.execute(items_stmt.offset(skip).limit(limit))).scalars().all()
        return SimulatorMutationListResponse(
            total=total,
            skip=skip,
            limit=limit,
            items=[SimulatorMutationSummaryResponse.model_validate(r) for r in rows],
        )

    @classmethod
    async def list_audit_logs(
        cls,
        db: AsyncSession,
        skip: int = 0,
        limit: int = 50,
        actor: str | None = None,
        action: str | None = None,
        entity_type: str | None = None,
    ) -> AuditLogListResponse:
        """List read-only audit log entries with pagination and filtering."""
        filters = []
        if actor is not None:
            filters.append(AuditLog.actor == actor)
        if action is not None:
            filters.append(AuditLog.action == action)
        if entity_type is not None:
            filters.append(AuditLog.entity_type == entity_type)

        total_stmt = select(func.count()).select_from(AuditLog)
        items_stmt = select(AuditLog).order_by(AuditLog.created_at.desc())
        if filters:
            total_stmt = total_stmt.where(*filters)
            items_stmt = items_stmt.where(*filters)

        total = int((await db.execute(total_stmt)).scalar_one() or 0)
        rows = (await db.execute(items_stmt.offset(skip).limit(limit))).scalars().all()
        return AuditLogListResponse(
            total=total,
            skip=skip,
            limit=limit,
            items=[AuditEventResponse.model_validate(r) for r in rows],
        )
