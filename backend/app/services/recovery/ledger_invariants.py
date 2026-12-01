"""Reusable Mutation Ledger Invariant Checker (Task 1.6.2.3).

Read-only diagnostic checker that validates all 12 mutation-ledger and
recovery-state invariants without mutating or silently repairing state.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.recovery import RecoveryAction
from app.db.models.recovery_attempt import RecoveryExecutionAttempt
from app.db.models.simulator_mutation import SimulatorMutation
from app.db.models.simulator_state import SimulatorState


@dataclass(frozen=True)
class LedgerInvariantViolation:
    """Single invariant violation with entity identifiers."""

    invariant_id: str
    description: str
    entity_type: str
    entity_id: str
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class LedgerInvariantReport:
    """Result of running all mutation ledger invariant checks."""

    checked_invariants: int
    total_mutations_checked: int
    violations: list[LedgerInvariantViolation] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        """Return True iff zero invariant violations were detected."""
        return len(self.violations) == 0


class MutationLedgerInvariantChecker:
    """Non-mutating invariant validator for simulator_mutations and recovery state."""

    @classmethod
    async def check_all(
        cls,
        db: AsyncSession,
        execution_id: uuid.UUID | None = None,
    ) -> LedgerInvariantReport:
        """Validate all 12 mutation-ledger invariants across persisted PostgreSQL rows.

        Args:
            db: Async SQLAlchemy session.
            execution_id: Optional simulator_execution_id filter to scope checks.

        Returns:
            LedgerInvariantReport containing any detected violations.
        """
        mut_stmt = select(SimulatorMutation).order_by(SimulatorMutation.created_at.asc())
        if execution_id is not None:
            mut_stmt = mut_stmt.where(SimulatorMutation.simulator_execution_id == execution_id)
        mutations = (await db.execute(mut_stmt)).scalars().all()

        act_stmt = select(RecoveryAction)
        if execution_id is not None:
            act_stmt = act_stmt.where(RecoveryAction.execution_id == execution_id)
        actions = {a.action_id: a for a in (await db.execute(act_stmt)).scalars().all()}

        att_stmt = select(RecoveryExecutionAttempt)
        if actions:
            att_stmt = att_stmt.where(
                RecoveryExecutionAttempt.recovery_action_id.in_(list(actions.keys()))
            )
        attempts = {att.attempt_id: att for att in (await db.execute(att_stmt)).scalars().all()}

        state_stmt = select(SimulatorState)
        if execution_id is not None:
            state_stmt = state_stmt.where(SimulatorState.execution_id == execution_id)
        states = {s.execution_id: s for s in (await db.execute(state_stmt)).scalars().all()}

        violations: list[LedgerInvariantViolation] = []
        seen_idem_keys: dict[str, uuid.UUID] = {}
        latest_mut_by_exec: dict[uuid.UUID, SimulatorMutation] = {}
        mutations_by_id = {m.mutation_id: m for m in mutations}

        for m in mutations:
            # 1 & 2. Committed/reversed mutation references valid recovery action & attempt
            if m.mutation_status in ("committed", "reversed"):
                if m.recovery_action_id not in actions:
                    violations.append(
                        LedgerInvariantViolation(
                            invariant_id="INV-01",
                            description="Committed mutation references missing recovery_action",
                            entity_type="simulator_mutation",
                            entity_id=str(m.mutation_id),
                            details={"recovery_action_id": str(m.recovery_action_id)},
                        )
                    )
                if m.attempt_id not in attempts:
                    violations.append(
                        LedgerInvariantViolation(
                            invariant_id="INV-02",
                            description="Committed mutation references missing attempt",
                            entity_type="simulator_mutation",
                            entity_id=str(m.mutation_id),
                            details={"attempt_id": str(m.attempt_id)},
                        )
                    )

            # 3. Idempotency keys are unique
            if m.idempotency_key in seen_idem_keys:
                violations.append(
                    LedgerInvariantViolation(
                        invariant_id="INV-03",
                        description="Duplicate mutation idempotency_key detected",
                        entity_type="simulator_mutation",
                        entity_id=str(m.mutation_id),
                        details={
                            "idempotency_key": m.idempotency_key,
                            "first_mutation_id": str(seen_idem_keys[m.idempotency_key]),
                        },
                    )
                )
            else:
                seen_idem_keys[m.idempotency_key] = m.mutation_id

            # 4. post_state_version > pre_state_version
            if m.mutation_status in ("committed", "reversed") and (
                m.post_state_version <= m.pre_state_version
            ):
                violations.append(
                    LedgerInvariantViolation(
                        invariant_id="INV-04",
                        description="post_state_version must exceed pre_state_version",
                        entity_type="simulator_mutation",
                        entity_id=str(m.mutation_id),
                        details={
                            "pre_state_version": m.pre_state_version,
                            "post_state_version": m.post_state_version,
                        },
                    )
                )

            # 6 & 7. Reversed mutation retains original record and points to separate rollback
            if m.mutation_status == "reversed":
                if (
                    not m.prior_state
                    or not m.resulting_state
                    or m.committed_at is None
                    or m.reversed_by_mutation_id is None
                    or m.reversed_at is None
                ):
                    violations.append(
                        LedgerInvariantViolation(
                            invariant_id="INV-06",
                            description="Reversed mutation missing original provenance or reversal link",
                            entity_type="simulator_mutation",
                            entity_id=str(m.mutation_id),
                        )
                    )
                elif m.reversed_by_mutation_id == m.mutation_id or (
                    m.reversed_by_mutation_id not in mutations_by_id
                ):
                    violations.append(
                        LedgerInvariantViolation(
                            invariant_id="INV-07",
                            description="Rollback must create a separate valid mutation record",
                            entity_type="simulator_mutation",
                            entity_id=str(m.mutation_id),
                            details={"reversed_by_mutation_id": str(m.reversed_by_mutation_id)},
                        )
                    )

            # 9. Failed attempt does not own a committed mutation
            att = attempts.get(m.attempt_id)
            if (
                att is not None
                and att.attempt_status == "failed"
                and m.mutation_status in ("committed", "reversed")
            ):
                violations.append(
                    LedgerInvariantViolation(
                        invariant_id="INV-09",
                        description="Failed attempt associated with committed mutation",
                        entity_type="recovery_execution_attempt",
                        entity_id=str(att.attempt_id),
                        details={"mutation_id": str(m.mutation_id)},
                    )
                )

            # 11. Failed mutation cannot have committed_at timestamp
            if m.mutation_status == "failed" and m.committed_at is not None:
                violations.append(
                    LedgerInvariantViolation(
                        invariant_id="INV-11",
                        description="Failed mutation has non-null committed_at",
                        entity_type="simulator_mutation",
                        entity_id=str(m.mutation_id),
                    )
                )

            if m.mutation_status in ("committed", "reversed"):
                prev = latest_mut_by_exec.get(m.simulator_execution_id)
                if prev is None or m.post_state_version >= prev.post_state_version:
                    latest_mut_by_exec[m.simulator_execution_id] = m

        # 5. SimulatorState reflects latest committed mutation version
        for eid, latest_m in latest_mut_by_exec.items():
            st = states.get(eid)
            if st is None or st.state_version < latest_m.post_state_version:
                violations.append(
                    LedgerInvariantViolation(
                        invariant_id="INV-05",
                        description="SimulatorState version lags behind latest committed mutation",
                        entity_type="simulator_state",
                        entity_id=str(eid),
                        details={
                            "state_version": st.state_version if st else None,
                            "ledger_post_version": latest_m.post_state_version,
                        },
                    )
                )

        # 8. No duplicate non-rollback committed mutations for the same recovery_action
        non_rb_by_action: dict[uuid.UUID, list[SimulatorMutation]] = {}
        for m in mutations:
            if m.mutation_type != "rollback_restore" and m.mutation_status in (
                "committed",
                "reversed",
            ):
                non_rb_by_action.setdefault(m.recovery_action_id, []).append(m)
        for aid, act_muts in non_rb_by_action.items():
            if len(act_muts) > 1:
                violations.append(
                    LedgerInvariantViolation(
                        invariant_id="INV-08",
                        description="Multiple committed non-rollback mutations for one action",
                        entity_type="recovery_action",
                        entity_id=str(aid),
                        details={"mutation_ids": [str(x.mutation_id) for x in act_muts]},
                    )
                )

        # 10. Terminal actions have completed_at populated
        terminal_statuses = {
            "succeeded",
            "failed",
            "timed_out",
            "cancelled",
            "rolled_back",
            "skipped",
        }
        for aid, act in actions.items():
            if act.status in terminal_statuses and act.completed_at is None:
                violations.append(
                    LedgerInvariantViolation(
                        invariant_id="INV-10",
                        description="Terminal recovery action missing completed_at",
                        entity_type="recovery_action",
                        entity_id=str(aid),
                        details={"status": act.status},
                    )
                )

            # 12. Verification failure does not imply automatic rollback
            if act.verification_status == "verified_failure":
                act_muts = non_rb_by_action.get(aid, [])
                has_rb = any(
                    m.recovery_action_id == aid and m.mutation_type == "rollback_restore"
                    for m in mutations
                )
                for m in act_muts:
                    if m.mutation_status == "reversed" and not has_rb:
                        violations.append(
                            LedgerInvariantViolation(
                                invariant_id="INV-12",
                                description=(
                                    "Mutation marked reversed on verification failure "
                                    "without rollback mutation"
                                ),
                                entity_type="simulator_mutation",
                                entity_id=str(m.mutation_id),
                            )
                        )

        return LedgerInvariantReport(
            checked_invariants=12,
            total_mutations_checked=len(mutations),
            violations=violations,
        )
