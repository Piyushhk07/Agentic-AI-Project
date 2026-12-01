"""Custom platform exception classes and domain error definitions."""

from __future__ import annotations

from typing import Any


class PlatformError(Exception):
    """Base exception for all domain-specific errors in the platform."""

    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}


class EntityNotFoundError(PlatformError):
    """Raised when an entity is not found in database."""

    def __init__(self, entity_type: str, entity_id: str) -> None:
        super().__init__(
            f"{entity_type} with ID '{entity_id}' not found.",
            {"entity_type": entity_type, "entity_id": entity_id},
        )


class ToolNotAllowedError(PlatformError):
    """Raised when an agent attempts to invoke a tool outside the security allowlist.

    Enforces AGENTS.md Section 8.3 (Tool Execution Allowlist).
    """

    def __init__(self, tool_name: str) -> None:
        super().__init__(
            f"Tool '{tool_name}' is not in ALLOWED_TOOLS allowlist.",
            {"tool_name": tool_name},
        )


class RecoverySafetyViolationError(PlatformError):
    """Raised when an automated recovery action violates safety bounds or circuit breakers."""

    def __init__(self, reason: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(f"Recovery safety violation: {reason}", details)


class UngroundedRcaError(PlatformError):
    """Raised when an LLM RCA diagnosis fails telemetry grounding verification.

    Enforces AGENTS.md Architecture Rule #7.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(f"LLM root cause diagnosis is ungrounded: {reason}")


class StreamBackpressureError(PlatformError):
    """Raised when Redis Streams buffer encounters memory limits or severe backpressure."""

    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(f"Stream buffer backpressure: {message}", details)


class TelemetrySerializationError(PlatformError):
    """Raised when telemetry event payload fails JSON serialization or schema validation."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"Telemetry event serialization failed: {reason}")


