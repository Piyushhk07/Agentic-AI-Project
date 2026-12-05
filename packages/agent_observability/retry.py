"""Bounded exponential backoff and retry helpers for event transport."""

from __future__ import annotations

import random

RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({408, 429, 500, 502, 503, 504})


def is_retryable_status(status_code: int) -> bool:
    """Return True if an HTTP status code is transient and safe to retry."""
    return status_code in RETRYABLE_STATUS_CODES


def compute_backoff_delay(
    attempt: int,
    base_seconds: float = 0.25,
    max_seconds: float = 2.0,
) -> float:
    """Compute bounded exponential backoff delay with full jitter."""
    exp = min(max_seconds, base_seconds * (2**attempt))
    return random.uniform(exp * 0.5, exp)

