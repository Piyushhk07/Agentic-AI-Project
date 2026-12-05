"""SQLAlchemy ORM models package.

Exports all 10 core entities defined in DATABASE_SCHEMA.md.
"""

from __future__ import annotations

from app.db.models.agent import Agent
from app.db.models.agent_credential import AgentCredential, AgentEventReceipt
from app.db.models.audit import AuditLog
from app.db.models.execution import Execution, ExecutionStep, ToolCall
from app.db.models.model import ModelVersion
from app.db.models.prediction import FailurePrediction
from app.db.models.rca import RcaReport
from app.db.models.recovery import RecoveryAction
from app.db.models.recovery_approval import RecoveryApproval
from app.db.models.recovery_attempt import RecoveryExecutionAttempt
from app.db.models.recovery_proposal import RecoveryProposal
from app.db.models.refresh_session import RefreshSession
from app.db.models.shadow_prediction import ShadowPrediction
from app.db.models.simulator_mutation import SimulatorMutation
from app.db.models.simulator_state import SimulatorState
from app.db.models.telemetry import TelemetryEvent
from app.db.models.user import User

__all__ = [
    "Agent",
    "AgentCredential",
    "AgentEventReceipt",
    "AuditLog",
    "Execution",
    "ExecutionStep",
    "FailurePrediction",
    "ModelVersion",
    "RcaReport",
    "RecoveryAction",
    "RecoveryApproval",
    "RecoveryExecutionAttempt",
    "RecoveryProposal",
    "RefreshSession",
    "ShadowPrediction",
    "SimulatorMutation",
    "SimulatorState",
    "TelemetryEvent",
    "ToolCall",
    "User",
]
