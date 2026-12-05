"""Reliable HTTP and in-memory event transport layers for agent_observability."""

from __future__ import annotations

import logging
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

import httpx

from agent_observability.config import ObserverConfig
from agent_observability.events import AgentEvent, AgentEventBatch
from agent_observability.exceptions import TransportError
from agent_observability.retry import compute_backoff_delay, is_retryable_status

logger = logging.getLogger(__name__)


@dataclass
class TransportStats:
    """Observable delivery and backpressure metrics for the SDK transport."""

    events_enqueued: int = 0
    events_sent: int = 0
    events_dropped: int = 0
    batches_sent: int = 0
    delivery_failures: int = 0
    retries_attempted: int = 0
    last_error: str | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def record_enqueued(self, count: int = 1) -> None:
        with self._lock:
            self.events_enqueued += count

    def record_dropped(self, count: int = 1) -> None:
        with self._lock:
            self.events_dropped += count

    def record_sent(self, event_count: int) -> None:
        with self._lock:
            self.events_sent += event_count
            self.batches_sent += 1

    def record_failure(self, err: str) -> None:
        with self._lock:
            self.delivery_failures += 1
            self.last_error = err[:300]

    def record_retry(self) -> None:
        with self._lock:
            self.retries_attempted += 1


class BaseTransport(ABC):
    """Abstract transport interface for delivering batches of AgentEvent objects."""

    stats: TransportStats

    @abstractmethod
    def send_batch(self, events: list[AgentEvent]) -> bool:
        """Send a batch of events synchronously. Returns True if accepted."""

    @abstractmethod
    def close(self) -> None:
        """Release underlying transport resources."""


class InMemoryTransport(BaseTransport):
    """Thread-safe in-memory transport for unit tests and local dry runs."""

    def __init__(self, should_fail: bool = False) -> None:
        self.stats = TransportStats()
        self.batches: list[list[AgentEvent]] = []
        self.events: list[AgentEvent] = []
        self.should_fail = should_fail
        self._lock = threading.Lock()

    def send_batch(self, events: list[AgentEvent]) -> bool:
        if not events:
            return True
        if self.should_fail:
            self.stats.record_failure("Simulated transport failure")
            return False
        with self._lock:
            self.batches.append(list(events))
            self.events.extend(events)
        self.stats.record_sent(len(events))
        return True

    def close(self) -> None:
        return None


class HttpEventTransport(BaseTransport):
    """Authenticated HTTP transport with bounded payload limits, timeouts, and retries."""

    def __init__(
        self,
        config: ObserverConfig,
        client: httpx.Client | None = None,
    ) -> None:
        self._config = config
        self._owns_client = client is None
        self._client = client or httpx.Client(
            timeout=httpx.Timeout(config.request_timeout_seconds),
        )
        self.stats = TransportStats()

    def _build_headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "agent-observability-sdk/1.0.0",
        }
        if self._config.api_key:
            headers["X-Agent-Key"] = self._config.api_key
        return headers

    def send_batch(self, events: list[AgentEvent]) -> bool:
        if not events:
            return True

        envelope = AgentEventBatch(events=events)
        body = envelope.to_canonical_json().encode("utf-8")
        if len(body) > self._config.max_payload_bytes:
            # Split oversized batch in half if possible, otherwise drop with metric
            if len(events) > 1:
                mid = len(events) // 2
                left_ok = self.send_batch(events[:mid])
                right_ok = self.send_batch(events[mid:])
                return left_ok and right_ok
            self.stats.record_dropped(1)
            self.stats.record_failure("Single event exceeds max_payload_bytes")
            logger.warning("Dropping oversized agent event %s (%d bytes)", events[0].event_id, len(body))
            return False

        headers = self._build_headers()
        last_exc: str = "Unknown transport error"
        for attempt in range(self._config.max_retries + 1):
            try:
                response = self._client.post(
                    self._config.ingest_url,
                    content=body,
                    headers=headers,
                )
                if 200 <= response.status_code < 300:
                    self.stats.record_sent(len(events))
                    return True
                last_exc = f"HTTP {response.status_code}"
                if not is_retryable_status(response.status_code):
                    break
            except httpx.HTTPError as exc:
                last_exc = f"{type(exc).__name__}: {exc}"

            if attempt < self._config.max_retries:
                self.stats.record_retry()
                delay = compute_backoff_delay(
                    attempt,
                    base_seconds=self._config.backoff_base_seconds,
                    max_seconds=self._config.backoff_max_seconds,
                )
                time.sleep(delay)

        self.stats.record_failure(last_exc)
        logger.warning("Failed to deliver %d agent events to %s: %s", len(events), self._config.ingest_url, last_exc)
        if not self._config.fail_silent:
            raise TransportError(last_exc)
        return False

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

