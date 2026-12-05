"""Secret and sensitive data redaction utilities for agent telemetry."""

from __future__ import annotations

import re
from typing import Any

REDACTED = "[REDACTED]"

SENSITIVE_KEY_TOKENS: frozenset[str] = frozenset(
    {
        "api_key",
        "apikey",
        "access_token",
        "refresh_token",
        "auth_token",
        "authorization",
        "bearer",
        "cookie",
        "cookies",
        "set_cookie",
        "secret",
        "secret_key",
        "password",
        "passwd",
        "credential",
        "credentials",
        "private_key",
        "token",
        "x_api_key",
        "x_agent_key",
        "prompt",
        "system_prompt",
        "raw_prompt",
    }
)

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-~+/]+=*"),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}\b"),
    re.compile(r"\bagk_[A-Za-z0-9_\-]{10,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{16,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"(?i)(password|passwd|secret|api_key|token)\s*[:=]\s*[^\s,;\"']+"),
)


def _is_sensitive_key(key: str, extra_keys: frozenset[str] = frozenset()) -> bool:
    normalized = key.strip().lower().replace("-", "_")
    if normalized in SENSITIVE_KEY_TOKENS or normalized in extra_keys:
        return True
    return any(
        suffix in normalized
        for suffix in ("_key", "_token", "_secret", "_password", "authorization", "cookie")
    )


def redact_string(value: str, max_length: int = 2000) -> str:
    """Scrub secret patterns from a string and truncate overly long values."""
    cleaned = value
    for pattern in _SECRET_PATTERNS:
        cleaned = pattern.sub(REDACTED, cleaned)
    if len(cleaned) > max_length:
        return cleaned[:max_length] + "...[TRUNCATED]"
    return cleaned


def redact_value(
    value: Any,
    extra_keys: frozenset[str] = frozenset(),
    depth: int = 0,
) -> Any:
    """Recursively redact sensitive keys and secret patterns from arbitrary data."""
    if depth > 6:
        return "[TRUNCATED_DEPTH]"
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, str):
        return redact_string(value)
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if _is_sensitive_key(key_str, extra_keys=extra_keys):
                result[key_str] = REDACTED
            else:
                result[key_str] = redact_value(v, extra_keys=extra_keys, depth=depth + 1)
        return result
    if isinstance(value, list | tuple | set):
        items = list(value)[:50]
        return [redact_value(item, extra_keys=extra_keys, depth=depth + 1) for item in items]
    return redact_string(str(value))


def redact_dict(
    data: dict[str, Any] | None,
    extra_keys: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Redact a dictionary safely, returning an empty dict if None."""
    if not data:
        return {}
    redacted = redact_value(data, extra_keys=extra_keys)
    return redacted if isinstance(redacted, dict) else {}
