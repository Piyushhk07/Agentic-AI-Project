"""Unit tests for centralized configuration and hardware constraint enforcement.

Complies with AGENTS.md Section 7.2 (Unit Tests).
"""

from __future__ import annotations

import pytest
from pydantic import SecretStr

from app.core.config import Settings


def test_settings_default_values(test_settings: Settings) -> None:
    """Verify safe default values match hardware-calibrated specifications."""
    assert test_settings.environment == "test"
    assert test_settings.ollama_rca_model == "qwen2.5:1.5b-instruct-q4_K_M"
    assert test_settings.ollama_context_length == 2048
    assert test_settings.ollama_num_parallel == 1
    assert test_settings.ollama_max_loaded_models == 1
    assert test_settings.embedding_device == "cpu"
    assert test_settings.embedding_model == "all-MiniLM-L6-v2"


def test_secret_str_redaction(test_settings: Settings) -> None:
    """Verify secrets are redacted in repr/str outputs (AGENTS.md Section 8.1)."""
    assert isinstance(test_settings.secret_key, SecretStr)
    repr_str = repr(test_settings.secret_key)
    assert "insecure" not in repr_str
    assert "**********" in repr_str


def test_allowed_tools_allowlist(test_settings: Settings) -> None:
    """Verify tool allowlist contains all authorized recovery and diagnosis tools."""
    assert "query_telemetry" in test_settings.allowed_tools
    assert "search_similar_failures" in test_settings.allowed_tools
    assert "execute_retry_strategy" in test_settings.allowed_tools
    assert "arbitrary_bash_command" not in test_settings.allowed_tools


def test_database_url_is_asyncpg(test_settings: Settings) -> None:
    """Verify database connection URL uses asyncpg driver."""
    assert "postgresql+asyncpg://" in test_settings.database_url

