"""Bounded thread-safe event batching and graceful shutdown."""

from __future__ import annotations

import threading
from collections import deque

from agent_observability.events import AgentEvent
from agent_observability.transport import BaseTransport


class BoundedEventBatcher:
    """Bounded in-memory queue that batches events and flushes without blocking agents."""

    def __init__(
        self,
        transport: BaseTransport,
        max_batch_size: int = 25,
        max_queue_size: int = 500,
        flush_interval_seconds: float = 1.0,
    ) -> None:
        self._transport = transport
        self._max_batch_size = max_batch_size
        self._max_queue_size = max_queue_size
        self._flush_interval = flush_interval_seconds
        self._queue: deque[AgentEvent] = deque()
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._closed = False
        self._worker = threading.Thread(
            target=self._flush_loop,
            name="agent-observability-flusher",
            daemon=True,
        )
        self._worker.start()

    def enqueue(self, event: AgentEvent) -> None:
        """Enqueue an event, dropping the oldest entry if the bounded queue is full."""
        with self._lock:
            if self._closed:
                return
            if len(self._queue) >= self._max_queue_size:
                self._queue.popleft()
                self._transport.stats.record_dropped(1)
            self._queue.append(event)
            self._transport.stats.record_enqueued(1)
            should_wake = len(self._queue) >= self._max_batch_size
        if should_wake:
            self._wake_event.set()

    def _drain_batch(self) -> list[AgentEvent]:
        with self._lock:
            batch: list[AgentEvent] = []
            while self._queue and len(batch) < self._max_batch_size:
                batch.append(self._queue.popleft())
            return batch

    def _flush_loop(self) -> None:
        while not self._stop_event.is_set():
            self._wake_event.wait(timeout=self._flush_interval)
            self._wake_event.clear()
            self.flush()

    def flush(self) -> None:
        """Synchronously flush all currently queued events in bounded batches."""
        while True:
            batch = self._drain_batch()
            if not batch:
                break
            self._transport.send_batch(batch)

    def shutdown(self, timeout_seconds: float = 2.0) -> None:
        """Flush pending events, stop background worker, and close transport."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._stop_event.set()
        self._wake_event.set()
        if self._worker.is_alive():
            self._worker.join(timeout=timeout_seconds)
        self.flush()
        self._transport.close()

    @property
    def queue_size(self) -> int:
        """Current number of buffered events."""
        with self._lock:
            return len(self._queue)

