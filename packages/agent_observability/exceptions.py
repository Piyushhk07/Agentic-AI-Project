"""Custom exception hierarchy for the agent_observability SDK."""

from __future__ import annotations


class ObservabilityError(Exception):
    """Base exception for agent observability SDK errors."""


class ConfigurationError(ObservabilityError):
    """Raised when SDK configuration is invalid."""


class EventValidationError(ObservabilityError):
    """Raised when an event fails schema validation."""


class TransportError(ObservabilityError):
    """Raised when event delivery fails and fail_silent is False."""

