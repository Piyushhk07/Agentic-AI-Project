"""Human-Approved Recovery Planning & Audit Service (Task 1.6.1).

Generates structured recovery proposals from eligible RCA reports, evaluates
risk deterministically on the server, manages the proposal approval lifecycle,
and logs every state change to the immutable ``audit_log`` table.

STRICTLY PLANNING & APPROVAL ONLY — NEVER executes remediation actions.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.audit import AuditLog
from app.db.models.rca import RcaReport
from app.db.models.recovery import RecoveryAction
from app.db.models.recovery_approval import RecoveryApproval
from app.db.models.recovery_proposal import RecoveryProposal
from app.schemas.recovery_schemas import (
    AuditEventResponse,
    RecoveryOverviewResponse,
    RecoveryProposalDetailResponse,
    RecoveryProposalListResponse,
    RecoveryProposalResponse,
)
from app.services.rca.evidence_collector import sanitize_text
from app.services.recovery.risk_evaluator import RiskEvaluator
from app.services.recovery.strategy_catalogue import (
    STRATEGY_CATALOGUE,
    FallbackRegistry,
    select_strategy,
)


def compute_proposal_content_hash(
    strategy_id: str,
    failure_category: str,
    preconditions: list[str],
    supporting_evidence_ids: list[str],
    risk_score: float,
    risk_level: str,
) -> str:
    """Compute deterministic SHA-256 hash over immutable proposal contents."""
    payload = json.dumps(
        {
            "strategy_id": strategy_id,
            "failure_category": failure_category,
            "preconditions": preconditions,
            "supporting_evidence_ids": supporting_evidence_ids,
            "risk_score": round(risk_score, 4),
            "risk_level": risk_level,
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class RecoveryProposalService:
    """Service managing recovery proposal creation, risk evaluation, and human approval."""

    @staticmethod
    async def _write_audit(
        db: AsyncSession,
        proposal_id: uuid.UUID,
        action: str,
        actor: str,
        prev_state: str | None,
        new_state: str,
        reason: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        entry = AuditLog(
            log_id=uuid.uuid4(),
            entity_type="recovery_proposal",
            entity_id=proposal_id,
            action=action,
            actor=actor,
            details={
                "previous_state": prev_state,
                "new_state": new_state,
                "reason": sanitize_text(reason, max_len=500) if reason else None,
                "metadata": metadata or {},
            },
        )
        db.add(entry)

    @classmethod
    async def create_proposal(
        cls,
        rca_report_id: uuid.UUID,
        db: AsyncSession,
        actor: str = "system_planner",
        preferred_strategy_id: str | None = None,
        ttl_minutes: int = 1440,
        fallback_registry: FallbackRegistry | None = None,
        created_by_user_id: uuid.UUID | None = None,
    ) -> RecoveryProposalResponse:
        """Create a recovery proposal from an eligible RCA report (or return active one)."""
        rca = await db.get(RcaReport, rca_report_id)
        if rca is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="RCA report not found",
            )
        if rca.rca_status not in ("completed", "provisional", "inconclusive"):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"RCA report status '{rca.rca_status}' is not eligible for proposal generation",
            )

        # Idempotency: return existing active proposal for this RCA report
        existing = (
            await db.execute(
                select(RecoveryProposal).where(
                    RecoveryProposal.rca_report_id == rca_report_id,
                    RecoveryProposal.proposal_status.in_(["proposed", "pending_approval"]),
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            return RecoveryProposalResponse.model_validate(existing)

        valid_ev_ids = {
            str(e.get("evidence_id"))
            for e in (rca.evidence or [])
            if isinstance(e, dict) and e.get("evidence_id")
        }
        payload = rca.report_payload if isinstance(rca.report_payload, dict) else {}
        raw_sup = payload.get("supporting_evidence_ids") or []
        supporting_ids = [str(eid) for eid in raw_sup if str(eid) in valid_ev_ids]
        if not supporting_ids and valid_ev_ids:
            supporting_ids = sorted(valid_ev_ids)[:4]

        strategy = select_strategy(
            failure_category=rca.failure_type,
            evidence_confidence=float(rca.confidence),
            has_supporting_evidence=bool(supporting_ids),
            fallback_registry=fallback_registry,
            preferred_strategy_id=preferred_strategy_id,
        )

        risk = RiskEvaluator.evaluate(
            strategy=strategy,
            evidence_confidence=float(rca.confidence),
            preconditions_verifiable=bool(supporting_ids),
            affected_executions_count=1,
        )

        initial_status = "blocked" if risk.is_blocked else "pending_approval"
        preconditions = list(strategy.preconditions)
        content_hash = compute_proposal_content_hash(
            strategy_id=strategy.strategy_id,
            failure_category=rca.failure_type,
            preconditions=preconditions,
            supporting_evidence_ids=supporting_ids,
            risk_score=risk.risk_score,
            risk_level=risk.risk_level,
        )
        now = datetime.now(UTC)
        proposal = RecoveryProposal(
            proposal_id=uuid.uuid4(),
            execution_id=rca.execution_id,
            rca_report_id=rca.report_id,
            proposal_version=1,
            content_hash=content_hash,
            strategy_id=strategy.strategy_id,
            failure_category=rca.failure_type,
            reason=sanitize_text(
                f"{strategy.description} Grounded in RCA ({rca.analysis_type}, "
                f"confidence={rca.confidence}): {rca.root_cause}",
                max_len=800,
            ),
            supporting_evidence_ids=supporting_ids,
            preconditions=preconditions,
            expected_benefit=strategy.expected_benefit,
            potential_risks=list(strategy.potential_side_effects),
            risk_score=risk.risk_score,
            risk_level=risk.risk_level,
            approval_requirement=risk.approval_requirement,
            risk_breakdown=risk.risk_breakdown,
            proposal_status=initial_status,
            created_by_user_id=created_by_user_id,
            expires_at=now + timedelta(minutes=ttl_minutes),
        )
        db.add(proposal)
        await db.flush()

        await cls._write_audit(
            db=db,
            proposal_id=proposal.proposal_id,
            action="create",
            actor=actor,
            prev_state=None,
            new_state="proposed",
            reason=f"Generated proposal using strategy '{strategy.strategy_id}'",
            metadata={"rca_report_id": str(rca.report_id), "proposal_version": 1},
        )
        await cls._write_audit(
            db=db,
            proposal_id=proposal.proposal_id,
            action="update",
            actor="risk_evaluator",
            prev_state="proposed",
            new_state=initial_status,
            reason=f"Risk evaluated as {risk.risk_level} ({risk.risk_score})",
            metadata={"risk_level": risk.risk_level, "risk_score": risk.risk_score},
        )
        await db.commit()
        await db.refresh(proposal)
        return RecoveryProposalResponse.model_validate(proposal)

    @classmethod
    async def _lock_and_validate_transition(
        cls,
        db: AsyncSession,
        proposal_id: uuid.UUID,
        expected_version: int,
        actor: str,
        attempted_action: str,
    ) -> RecoveryProposal:
        stmt = (
            select(RecoveryProposal)
            .where(RecoveryProposal.proposal_id == proposal_id)
            .with_for_update()
        )
        proposal = (await db.execute(stmt)).scalar_one_or_none()
        if proposal is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Recovery proposal not found",
            )

        now = datetime.now(UTC)
        if (
            proposal.proposal_status == "pending_approval"
            and proposal.expires_at is not None
            and now > _ensure_utc(proposal.expires_at)
        ):
            proposal.proposal_status = "expired"
            await cls._write_audit(
                db=db,
                proposal_id=proposal.proposal_id,
                action="expire",
                actor=actor,
                prev_state="pending_approval",
                new_state="expired",
                reason="Proposal expired before review",
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Proposal has expired and cannot be reviewed",
            )

        if proposal.proposal_status == "blocked" or proposal.risk_level == "CRITICAL":
            await cls._write_audit(
                db=db,
                proposal_id=proposal.proposal_id,
                action="invalid_approval",
                actor=actor,
                prev_state=proposal.proposal_status,
                new_state=proposal.proposal_status,
                reason=f"Attempted '{attempted_action}' on CRITICAL/blocked proposal",
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="CRITICAL proposals are blocked; manual investigation required",
            )

        if proposal.proposal_status != "pending_approval":
            await cls._write_audit(
                db=db,
                proposal_id=proposal.proposal_id,
                action="invalid_approval",
                actor=actor,
                prev_state=proposal.proposal_status,
                new_state=proposal.proposal_status,
                reason=f"Invalid transition '{attempted_action}' from '{proposal.proposal_status}'",
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Cannot {attempted_action} proposal in status '{proposal.proposal_status}'",
            )

        expected_hash = compute_proposal_content_hash(
            strategy_id=proposal.strategy_id,
            failure_category=proposal.failure_category,
            preconditions=list(proposal.preconditions or []),
            supporting_evidence_ids=list(proposal.supporting_evidence_ids or []),
            risk_score=float(proposal.risk_score),
            risk_level=proposal.risk_level,
        )
        if proposal.proposal_version != expected_version or proposal.content_hash != expected_hash:
            await cls._write_audit(
                db=db,
                proposal_id=proposal.proposal_id,
                action="invalid_approval",
                actor=actor,
                prev_state=proposal.proposal_status,
                new_state=proposal.proposal_status,
                reason=(
                    f"Version or content-hash mismatch (expected_v={expected_version}, "
                    f"actual_v={proposal.proposal_version})"
                ),
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Stale proposal version or modified proposal contents",
            )
        return proposal

    @classmethod
    async def approve_proposal(
        cls,
        proposal_id: uuid.UUID,
        proposal_version: int,
        reviewer_id: str,
        decision_reason: str | None,
        db: AsyncSession,
        approver_user_id: uuid.UUID | None = None,
    ) -> RecoveryProposalResponse:
        """Approve a pending recovery proposal (approval record only; no execution)."""
        proposal = await cls._lock_and_validate_transition(
            db, proposal_id, proposal_version, reviewer_id, "approve"
        )
        if (
            proposal.created_by_user_id is not None
            and approver_user_id is not None
            and proposal.created_by_user_id == approver_user_id
        ):
            await cls._write_audit(
                db=db,
                proposal_id=proposal.proposal_id,
                action="invalid_approval",
                actor=reviewer_id,
                prev_state=proposal.proposal_status,
                new_state=proposal.proposal_status,
                reason="Separation of duties violation: creator cannot self-approve",
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Separation of duties: proposal creator cannot approve their own proposal",
            )
        proposal.proposal_status = "approved"
        proposal.reviewer_id = reviewer_id
        proposal.decision_reason = sanitize_text(decision_reason, max_len=1000) if decision_reason else None
        proposal.decided_at = datetime.now(UTC)

        approval = RecoveryApproval(
            approval_id=uuid.uuid4(),
            proposal_id=proposal.proposal_id,
            proposal_version=proposal.proposal_version,
            approved_content_hash=proposal.content_hash,
            approval_type="execution",
            reviewer_id=reviewer_id,
            decision_reason=proposal.decision_reason,
            is_valid=True,
        )
        db.add(approval)
        await db.flush()

        await cls._write_audit(
            db=db,
            proposal_id=proposal.proposal_id,
            action="approve",
            actor=reviewer_id,
            prev_state="pending_approval",
            new_state="approved",
            reason=proposal.decision_reason or "Approved by reviewer (planning record only)",
            metadata={
                "proposal_version": proposal.proposal_version,
                "risk_level": proposal.risk_level,
                "approval_id": str(approval.approval_id),
            },
        )
        await db.commit()
        await db.refresh(proposal)
        return RecoveryProposalResponse.model_validate(proposal)

    @classmethod
    async def reject_proposal(
        cls,
        proposal_id: uuid.UUID,
        proposal_version: int,
        reviewer_id: str,
        decision_reason: str,
        db: AsyncSession,
    ) -> RecoveryProposalResponse:
        """Reject a pending recovery proposal with a mandatory reason."""
        proposal = await cls._lock_and_validate_transition(
            db, proposal_id, proposal_version, reviewer_id, "reject"
        )
        proposal.proposal_status = "rejected"
        proposal.reviewer_id = reviewer_id
        proposal.decision_reason = sanitize_text(decision_reason, max_len=1000)
        proposal.decided_at = datetime.now(UTC)

        await cls._write_audit(
            db=db,
            proposal_id=proposal.proposal_id,
            action="reject",
            actor=reviewer_id,
            prev_state="pending_approval",
            new_state="rejected",
            reason=proposal.decision_reason,
            metadata={"proposal_version": proposal.proposal_version},
        )
        await db.commit()
        await db.refresh(proposal)
        return RecoveryProposalResponse.model_validate(proposal)

    @classmethod
    async def cancel_proposal(
        cls,
        proposal_id: uuid.UUID,
        proposal_version: int,
        reviewer_id: str,
        decision_reason: str | None,
        db: AsyncSession,
    ) -> RecoveryProposalResponse:
        """Cancel a pending recovery proposal."""
        proposal = await cls._lock_and_validate_transition(
            db, proposal_id, proposal_version, reviewer_id, "cancel"
        )
        proposal.proposal_status = "cancelled"
        proposal.reviewer_id = reviewer_id
        proposal.decision_reason = sanitize_text(decision_reason, max_len=1000) if decision_reason else None
        proposal.decided_at = datetime.now(UTC)

        await cls._write_audit(
            db=db,
            proposal_id=proposal.proposal_id,
            action="cancel",
            actor=reviewer_id,
            prev_state="pending_approval",
            new_state="cancelled",
            reason=proposal.decision_reason or "Cancelled by reviewer",
            metadata={"proposal_version": proposal.proposal_version},
        )
        await db.commit()
        await db.refresh(proposal)
        return RecoveryProposalResponse.model_validate(proposal)

    @classmethod
    async def list_proposals(
        cls,
        db: AsyncSession,
        skip: int = 0,
        limit: int = 50,
        execution_id: uuid.UUID | None = None,
        rca_report_id: uuid.UUID | None = None,
        proposal_status: str | None = None,
        risk_level: str | None = None,
    ) -> RecoveryProposalListResponse:
        filters = []
        if execution_id is not None:
            filters.append(RecoveryProposal.execution_id == execution_id)
        if rca_report_id is not None:
            filters.append(RecoveryProposal.rca_report_id == rca_report_id)
        if proposal_status is not None:
            filters.append(RecoveryProposal.proposal_status == proposal_status)
        if risk_level is not None:
            filters.append(RecoveryProposal.risk_level == risk_level)

        total_stmt = select(func.count(RecoveryProposal.proposal_id))
        items_stmt = select(RecoveryProposal).order_by(RecoveryProposal.created_at.desc())
        if filters:
            total_stmt = total_stmt.where(*filters)
            items_stmt = items_stmt.where(*filters)

        total = int((await db.execute(total_stmt)).scalar_one() or 0)
        rows = (await db.execute(items_stmt.offset(skip).limit(limit))).scalars().all()
        return RecoveryProposalListResponse(
            total=total,
            skip=skip,
            limit=limit,
            items=[RecoveryProposalResponse.model_validate(r) for r in rows],
        )

    @classmethod
    async def get_proposal_detail(
        cls,
        proposal_id: uuid.UUID,
        db: AsyncSession,
    ) -> RecoveryProposalDetailResponse | None:
        prop = await db.get(RecoveryProposal, proposal_id)
        if prop is None:
            return None
        audit_rows = (
            await db.execute(
                select(AuditLog)
                .where(
                    AuditLog.entity_type == "recovery_proposal",
                    AuditLog.entity_id == proposal_id,
                )
                .order_by(AuditLog.created_at.asc())
            )
        ).scalars().all()
        base = RecoveryProposalResponse.model_validate(prop)
        return RecoveryProposalDetailResponse(
            **base.model_dump(),
            audit_history=[AuditEventResponse.model_validate(a) for a in audit_rows],
        )

    @classmethod
    async def get_overview(cls, db: AsyncSession | None) -> RecoveryOverviewResponse:
        if db is None:
            return RecoveryOverviewResponse(
                total_proposals=0,
                pending_approval_count=0,
                approved_count=0,
                rejected_count=0,
                blocked_count=0,
                cancelled_count=0,
                expired_count=0,
                by_risk_level={},
                executed_actions_count=0,
            )
        rows = (
            await db.execute(
                select(RecoveryProposal.proposal_status, func.count(RecoveryProposal.proposal_id))
                .group_by(RecoveryProposal.proposal_status)
            )
        ).all()
        by_status = {str(s): int(c) for s, c in rows}
        risk_rows = (
            await db.execute(
                select(RecoveryProposal.risk_level, func.count(RecoveryProposal.proposal_id))
                .group_by(RecoveryProposal.risk_level)
            )
        ).all()
        by_risk = {str(r): int(c) for r, c in risk_rows}
        exec_actions = int(
            (await db.execute(select(func.count(RecoveryAction.action_id)))).scalar_one() or 0
        )
        return RecoveryOverviewResponse(
            total_proposals=sum(by_status.values()),
            pending_approval_count=by_status.get("pending_approval", 0),
            approved_count=by_status.get("approved", 0),
            rejected_count=by_status.get("rejected", 0),
            blocked_count=by_status.get("blocked", 0),
            cancelled_count=by_status.get("cancelled", 0),
            expired_count=by_status.get("expired", 0),
            by_risk_level=by_risk,
            executed_actions_count=exec_actions,
        )

    @staticmethod
    def strategy_count() -> int:
        return len(STRATEGY_CATALOGUE)

