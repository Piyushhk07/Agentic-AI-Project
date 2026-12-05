"""Centralized application configuration using pydantic-settings.

Enforces typed, environment-driven configuration with safe defaults
calibrated for development on Windows / GTX 1650 (4 GB VRAM) / 8 GB RAM.
Complies with AGENTS.md Architecture Rule #4 (No hardcoded configuration)
and Section 8.1 (SecretStr for sensitive credentials).
"""

from __future__ import annotations

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Platform-wide configuration settings loaded from environment or .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Application Environment
    environment: str = Field(
        default="development", description="Runtime environment (development, test, production)"
    )
    log_level: str = Field(
        default="INFO", description="Logging verbosity (DEBUG, INFO, WARNING, ERROR, CRITICAL)"
    )
    app_host: str = Field(default="0.0.0.0", description="API server bind host")
    app_port: int = Field(default=8000, description="API server bind port")
    allowed_origins: list[str] = Field(
        default=["http://localhost:5173", "http://127.0.0.1:5173", "http://localhost:3000"],
        description="Allowed CORS origins",
    )
    cors_allow_methods: list[str] = Field(
        default=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        description="Explicitly allowed CORS HTTP methods",
    )
    cors_allow_headers: list[str] = Field(
        default=["Authorization", "Content-Type"],
        description="Explicitly allowed CORS request headers",
    )

    # Security & Auth
    secret_key: SecretStr = Field(
        default=SecretStr("insecure-dev-secret-key-change-in-production-min-32-chars"),
        description="Cryptographic secret key for signing JWT tokens",
    )
    jwt_algorithm: str = Field(default="HS256", description="JWT signing algorithm")
    jwt_issuer: str = Field(default="agentic-reliability-platform", description="JWT issuer claim")
    jwt_audience: str = Field(default="agentic-reliability-api", description="JWT audience claim")
    access_token_expire_minutes: int = Field(
        default=15, description="Access JWT validity in minutes"
    )
    refresh_token_expire_days: int = Field(default=7, description="Refresh token validity in days")
    auth_cookie_name: str = Field(
        default="refresh_token", description="HttpOnly refresh cookie name"
    )
    auth_cookie_secure: bool = Field(default=False, description="Set Secure flag on auth cookie")
    auth_cookie_samesite: str = Field(default="lax", description="SameSite policy for auth cookie")
    auth_cookie_domain: str | None = Field(default=None, description="Optional cookie domain")
    auth_cookie_path: str = Field(default="/api/v1/auth", description="Cookie path scope")
    auth_rate_limit_fail_closed: bool = Field(
        default=False,
        description="Reject logins with 503 when Redis rate limiter is unavailable (true in prod)",
    )
    login_rate_limit_attempts: int = Field(default=10, description="Max login attempts per window")
    login_rate_limit_window_seconds: int = Field(default=60, description="Login rate-limit window")
    agent_ingest_rate_limit_per_minute: int = Field(
        default=300,
        ge=1,
        description="Maximum agent event ingestion requests per minute per agent",
    )
    agent_ingest_max_batch_size: int = Field(
        default=100,
        ge=1,
        le=500,
        description="Maximum events accepted in a single POST /api/v1/agent-events batch",
    )
    agent_ingest_max_payload_bytes: int = Field(
        default=524_288,
        ge=1024,
        description="Maximum raw HTTP body bytes accepted for agent event ingestion",
    )
    bootstrap_admin_email: str = Field(
        default="admin@agentic.local",
        description="Bootstrap administrator email for initial setup script",
    )
    bootstrap_admin_password: SecretStr = Field(
        default=SecretStr("ChangeMeAdmin123!"),
        description="Bootstrap administrator password for initial setup script",
    )

    def validate_security_configuration(self) -> None:
        """Fail fast if insecure cookie, CORS, or secret settings are used in production."""
        if "*" in self.allowed_origins:
            raise ValueError("Wildcard '*' in allowed_origins is forbidden with credentialed CORS")
        if self.auth_cookie_samesite.lower() == "none" and not self.auth_cookie_secure:
            raise ValueError("SameSite=None cookies require auth_cookie_secure=True")

        if self.environment.strip().lower() == "production":
            if not self.auth_cookie_secure:
                raise ValueError("Production mode requires auth_cookie_secure=True (HTTPS)")
            secret_val = self.secret_key.get_secret_value()
            if len(secret_val) < 32 or "insecure-dev-secret-key" in secret_val:
                raise ValueError("Production mode requires a strong >=32-char SECRET_KEY")
            if not self.auth_rate_limit_fail_closed:
                raise ValueError("Production mode requires auth_rate_limit_fail_closed=True")

    # Database (PostgreSQL 16 with pgvector)
    database_url: str = Field(
        default="postgresql+asyncpg://postgres:postgres@localhost:5432/ragplatform",
        description="SQLAlchemy async PostgreSQL connection URL with asyncpg driver",
    )
    database_pool_size: int = Field(default=10, description="Async engine connection pool size")
    database_max_overflow: int = Field(
        default=5, description="Maximum overflow connections beyond pool size"
    )
    database_pool_timeout: int = Field(
        default=30, description="Pool connection acquisition timeout in seconds"
    )

    # Redis (Cache, Pub/Sub & Telemetry Stream Buffer)
    redis_url: str = Field(default="redis://localhost:6379/0", description="Redis connection URL")
    redis_stream_key: str = Field(
        default="telemetry:events", description="Redis Streams key for incoming telemetry events"
    )
    redis_stream_group: str = Field(
        default="telemetry_consumer_group",
        description="Consumer group name for telemetry stream processing",
    )

    # Local LLM Inference (Ollama on Windows Host)
    # Hardware calibrated: GTX 1650 (4 GB VRAM), 2048 context window, 1 concurrent request
    ollama_base_url: str = Field(
        default="http://localhost:11434", description="Ollama server REST API base URL"
    )
    ollama_rca_model: str = Field(
        default="qwen2.5:1.5b-instruct-q4_K_M",
        description="Primary local LLM model for Root Cause Analysis (fits in ~900 MB VRAM)",
    )
    ollama_rca_model_experimental: str = Field(
        default="qwen2.5:3b-instruct-q4_K_M",
        description="Optional experimental local LLM for complex RCA (requires ~2.0 GB VRAM)",
    )
    ollama_context_length: int = Field(
        default=2048,
        description="Hard ceiling on LLM prompt+output token context window to prevent VRAM overflow",
    )
    ollama_max_loaded_models: int = Field(
        default=1, description="Strict limit of models resident in memory simultaneously"
    )
    ollama_num_parallel: int = Field(
        default=1, description="Strict limit of concurrent inference requests to preserve VRAM"
    )
    ollama_timeout_seconds: float = Field(
        default=10.0,
        description="Maximum wall-clock seconds to wait for Ollama response before fallback",
    )
    ollama_connect_timeout_seconds: float = Field(
        default=0.5, description="Fast TCP connect timeout in seconds for local Ollama"
    )
    ollama_health_cache_ttl_seconds: float = Field(
        default=15.0, description="TTL in seconds for cached Ollama health status"
    )
    ollama_circuit_failure_threshold: int = Field(
        default=2, description="Consecutive Ollama failures before opening circuit breaker"
    )
    ollama_circuit_cooldown_seconds: float = Field(
        default=30.0, description="Cooldown in seconds before half-open Ollama retry"
    )

    # Vector Embeddings (CPU-first for MVP)
    embedding_model: str = Field(
        default="all-MiniLM-L6-v2",
        description="Sentence-transformers embedding model for pgvector semantic search (384 dimensions)",
    )
    embedding_device: str = Field(
        default="cpu", description="Compute device for embedding inference (CPU-only to save VRAM)"
    )

    # Optional Cloud LLM (Gemini API)
    gemini_api_key: SecretStr | None = Field(
        default=None, description="Optional Google Gemini API key"
    )
    use_gemini_for_rca: bool = Field(
        default=False, description="Whether to route RCA narratives to Gemini"
    )

    # Observability
    otel_service_name: str = Field(
        default="agentic-reliability-platform", description="OpenTelemetry service name"
    )
    otel_exporter_otlp_endpoint: str = Field(
        default="http://localhost:4317", description="OTLP collector gRPC/HTTP endpoint"
    )
    prometheus_enabled: bool = Field(
        default=True, description="Expose Prometheus metrics endpoint at /metrics"
    )

    # Shadow-Mode In-Flight Checkpoint Prediction (Task 1.4.4.3 — Read-Only)
    shadow_prediction_enabled: bool = Field(
        default=True,
        description="Enable read-only in-flight shadow failure prediction (never triggers recovery)",
    )
    shadow_model_dir: str = Field(
        default="ml/artifacts/shadow_checkpoint_v1",
        description="Directory containing Variant B XGBoost model, Platt calibrator, and manifest",
    )
    shadow_model_version: str = Field(
        default="checkpoint-xgb-b-v1.0.0",
        description="Expected shadow model version string",
    )
    shadow_feature_schema_version: str = Field(
        default="1.0.0",
        description="Expected checkpoint feature schema version",
    )
    shadow_threshold: float = Field(
        default=0.58,
        description="Calibrated probability threshold for shadow alert decision",
    )
    shadow_redis_stream_key: str = Field(
        default="telemetry:shadow_checkpoints",
        description="Dedicated Redis Stream for shadow checkpoint triggers (isolated from telemetry:events)",
    )
    shadow_redis_stream_group: str = Field(
        default="shadow_prediction_group",
        description="Redis consumer group for shadow checkpoint prediction worker",
    )
    shadow_worker_concurrency: int = Field(
        default=2,
        description="Maximum concurrent shadow prediction evaluations",
    )
    shadow_queue_maxsize: int = Field(
        default=500,
        description="Bounded queue size for shadow checkpoint worker",
    )
    shadow_inference_timeout_seconds: float = Field(
        default=2.0,
        description="Timeout in seconds for a single shadow inference call",
    )

    # Agentic Root Cause Analysis (RCA) Pipeline (Task 1.5.1 — Read-Only)
    rca_enabled: bool = Field(
        default=True,
        description="Enable read-only evidence-grounded Root Cause Analysis pipeline",
    )
    rca_redis_stream_key: str = Field(
        default="telemetry:rca_requests",
        description="Dedicated Redis Stream for async RCA requests (isolated from telemetry and shadow)",
    )
    rca_redis_stream_group: str = Field(
        default="rca_consumer_group",
        description="Redis consumer group for RCA background worker",
    )
    rca_worker_concurrency: int = Field(
        default=2,
        description="Maximum concurrent RCA jobs in the background worker",
    )
    rca_predictive_alert_threshold: float = Field(
        default=0.58,
        description="Minimum calibrated shadow probability required to trigger predictive RCA",
    )

    # Controlled Sandboxed Recovery Execution (Task 1.6.2 — Disabled by default)
    recovery_execution_enabled: bool = Field(
        default=False,
        description="Global kill switch for sandboxed simulator recovery execution (default False)",
    )
    recovery_dry_run_enabled: bool = Field(
        default=True,
        description="Allow dry-run recovery plan validation even when execution is disabled",
    )
    autonomous_execution_enabled: bool = Field(
        default=False,
        description="Must remain False; autonomous recovery execution is strictly disabled",
    )
    recovery_execution_timeout_seconds: float = Field(
        default=5.0,
        description="Maximum wall-clock seconds for a single sandboxed recovery adapter call",
    )
    recovery_execution_max_retries: int = Field(
        default=2,
        description="Maximum bounded retry attempts for transient simulator recovery failures",
    )

    # Tool Execution Allowlist (AGENTS.md Section 8.3)
    allowed_tools: frozenset[str] = frozenset(
        {
            "query_telemetry",
            "search_similar_failures",
            "execute_retry_strategy",
            "notify_on_call",
            "checkpoint_restore",
            "context_compress",
        }
    )


settings = Settings()
