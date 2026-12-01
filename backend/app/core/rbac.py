"""Role-Based Access Control (RBAC) permission definitions and role mappings."""

from __future__ import annotations

VALID_ROLES: frozenset[str] = frozenset({"ADMIN", "OPERATOR", "REVIEWER", "VIEWER"})


class Permission:
    """Explicit permission identifiers enforced on backend routes."""

    EXECUTIONS_READ = "executions.read"
    EXECUTIONS_SIMULATE = "executions.simulate"
    PREDICTIONS_READ = "predictions.read"
    RCA_READ = "rca.read"
    RCA_TRIGGER = "rca.trigger"
    RECOVERY_PROPOSALS_CREATE = "recovery.proposals.create"
    RECOVERY_PROPOSALS_APPROVE = "recovery.proposals.approve"
    RECOVERY_PROPOSALS_REJECT = "recovery.proposals.reject"
    RECOVERY_EXECUTE = "recovery.execute"
    RECOVERY_ROLLBACK = "recovery.rollback"
    RECOVERY_RECONCILE = "recovery.reconcile"
    LEDGER_READ = "ledger.read"
    AUDIT_READ = "audit.read"
    USERS_MANAGE = "users.manage"
    SYSTEM_CONFIGURE = "system.configure"


ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "VIEWER": frozenset(
        {
            Permission.EXECUTIONS_READ,
            Permission.PREDICTIONS_READ,
            Permission.RCA_READ,
            Permission.LEDGER_READ,
        }
    ),
    "OPERATOR": frozenset(
        {
            Permission.EXECUTIONS_READ,
            Permission.EXECUTIONS_SIMULATE,
            Permission.PREDICTIONS_READ,
            Permission.RCA_READ,
            Permission.RCA_TRIGGER,
            Permission.RECOVERY_PROPOSALS_CREATE,
            Permission.RECOVERY_EXECUTE,
            Permission.RECOVERY_RECONCILE,
            Permission.LEDGER_READ,
        }
    ),
    "REVIEWER": frozenset(
        {
            Permission.EXECUTIONS_READ,
            Permission.PREDICTIONS_READ,
            Permission.RCA_READ,
            Permission.RECOVERY_PROPOSALS_APPROVE,
            Permission.RECOVERY_PROPOSALS_REJECT,
            Permission.RECOVERY_ROLLBACK,
            Permission.LEDGER_READ,
            Permission.AUDIT_READ,
        }
    ),
    "ADMIN": frozenset(
        {
            Permission.EXECUTIONS_READ,
            Permission.EXECUTIONS_SIMULATE,
            Permission.PREDICTIONS_READ,
            Permission.RCA_READ,
            Permission.RCA_TRIGGER,
            Permission.RECOVERY_PROPOSALS_CREATE,
            Permission.RECOVERY_PROPOSALS_APPROVE,
            Permission.RECOVERY_PROPOSALS_REJECT,
            Permission.RECOVERY_EXECUTE,
            Permission.RECOVERY_ROLLBACK,
            Permission.RECOVERY_RECONCILE,
            Permission.LEDGER_READ,
            Permission.AUDIT_READ,
            Permission.USERS_MANAGE,
            Permission.SYSTEM_CONFIGURE,
        }
    ),
}


def has_permission(role: str, permission: str) -> bool:
    """Return True if the given role grants the requested permission."""
    return permission in ROLE_PERMISSIONS.get(role, frozenset())
