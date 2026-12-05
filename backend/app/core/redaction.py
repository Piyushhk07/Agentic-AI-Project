"""Server-side secret redaction for untrusted agent telemetry payloads."""

from __future__ import annotations

import re
from typing import Any

REDACTED = "[REDACTED]"

_SENSITIVE_KEYS: frozenset[str] = frozenset(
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


def sanitize_text(value: str | None, max_length: int = 1500) -> str | None:
    """Scrub secret patterns from text and enforce a bounded length."""
    if value is None:
        return None
    cleaned = value
    for pattern in _SECRET_PATTERNS:
        cleaned = pattern.sub(REDACTED, cleaned)
    if len(cleaned) > max_length:
        return cleaned[:max_length] + "...[TRUNCATED]"
    return cleaned


def sanitize_metadata(value: Any, depth: int = 0) -> Any:
    """Recursively redact sensitive keys and patterns from untrusted metadata."""
    if depth > 6:
        return "[TRUNCATED_DEPTH]"
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, str):
        return sanitize_text(value, max_length=2000)
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            key = str(k)
            norm = key.strip().lower().replace("-", "_")
            if norm in _SENSITIVE_KEYS or any(
                s in norm for s in ("_key", "_token", "_secret", "_password", "authorization", "cookie")
            ):
                out[key] = REDACTED
            else:
                out[key] = sanitize_metadata(v, depth=depth + 1)
        return out
    if isinstance(value, list | tuple | set):
        return [sanitize_metadata(item, depth=depth + 1) for item in list(value)[:50]]
    return sanitize_text(str(value), max_length=500)
