"""Configuration for the agent_observability SDK."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field


@dataclass(frozen=True)
class ObserverConfig:
    """Configuration controlling SDK batching, transport, retries, and redaction."""

    agent_name: str
    endpoint: str = "http://localhost:8000"
    api_key: str | None = field(default=None, repr=False)
    agent_id: uuid.UUID | None = None
    ingest_path: str = "/api/v1/agent-events"
    max_batch_size: int = 25
    max_queue_size: int = 500
    max_payload_bytes: int = 262_144  # 256 KiB
    flush_interval_seconds: float = 1.0
    request_timeout_seconds: float = 3.0
    max_retries: int = 2
    backoff_base_seconds: float = 0.25
    backoff_max_seconds: float = 2.0
    fail_silent: bool = True
    extra_redacted_keys: frozenset[str] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        if not self.agent_name or not self.agent_name.strip():
            raise ValueError("agent_name must be non-empty")
        if self.max_batch_size < 1:
            raise ValueError("max_batch_size must be >= 1")
        if self.max_queue_size < self.max_batch_size:
            raise ValueError("max_queue_size must be >= max_batch_size")
        if self.request_timeout_seconds <= 0:
            raise ValueError("request_timeout_seconds must be > 0")
        if self.max_retries < 0:
            raise ValueError("max_retries must be >= 0")

    @property
    def ingest_url(self) -> str:
        """Return the full ingestion endpoint URL."""
        return f"{self.endpoint.rstrip('/')}/{self.ingest_path.lstrip('/')}"

