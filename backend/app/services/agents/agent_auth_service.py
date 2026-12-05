"""Agent registration, hashed credential lifecycle, and ingestion rate limiting."""

from __future__ import annotations

import hashlib
import logging
import secrets
import time
import uuid
from datetime import UTC, datetime

import redis.asyncio as aioredis
from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.agent import Agent
from app.db.models.agent_credential import AgentCredential
from app.db.models.audit import AuditLog
from app.db.models.user import User
from app.schemas.agent_schemas import (
    AgentCreateRequest,
    AgentCredentialIssuedResponse,
    AgentCredentialSummaryResponse,
    AgentResponse,
)

logger = logging.getLogger(__name__)

AGENT_KEY_PREFIX = "agk_"
REQUIRED_INGEST_SCOPE = "agent:events:write"

_AGENT_RL_LUA = """
local current = redis.call("INCR", KEYS[1])
if current == 1 then
    redis.call("PEXPIRE", KEYS[1], ARGV[1])
end
local pttl = redis.call("PTTL", KEYS[1])
return {current, pttl}
"""

_FALLBACK_AGENT_RL: dict[str, list[float]] = {}


def hash_agent_key(raw_key: str) -> str:
    """Compute SHA-256 hex digest of an agent API key."""
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def generate_agent_key() -> tuple[str, str, str]:
    """Generate a new (raw_key, key_prefix, key_hash) tuple."""
    token = secrets.token_urlsafe(24)
    raw_key = f"{AGENT_KEY_PREFIX}{token}"
    key_prefix = raw_key[:12]
    return raw_key, key_prefix, hash_agent_key(raw_key)


def _fallback_agent_rate_limit(bucket_key: str, limit: int, window_sec: int) -> int | None:
    now = time.monotonic()
    cutoff = now - window_sec
    entries = [ts for ts in _FALLBACK_AGENT_RL.get(bucket_key, []) if ts > cutoff]
    if len(entries) >= limit:
        _FALLBACK_AGENT_RL[bucket_key] = entries
        return max(1, int(window_sec - (now - entries[0])))
    entries.append(now)
    _FALLBACK_AGENT_RL[bucket_key] = entries
    return None


class AgentAuthService:
    """Service managing agent identities, hashed API keys, and per-agent rate limits."""

    @staticmethod
    async def register_agent(
        payload: AgentCreateRequest,
        actor: User,
        db: AsyncSession,
    ) -> AgentResponse:
        """Register a new external agent (or return 409 if name already exists)."""
        existing = await db.execute(select(Agent).where(Agent.name == payload.name))
        if existing.scalar_one_or_none() is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Agent with name '{payload.name}' already exists",
            )

        agent = Agent(
            agent_id=uuid.uuid4(),
            name=payload.name,
            type=payload.type,
            config=payload.config.model_dump(),
        )
        db.add(agent)
        await db.flush()

        db.add(
            AuditLog(
                entity_type="agent",
                entity_id=agent.agent_id,
                action="agent_registered",
                actor=actor.email,
                details={"name": agent.name, "type": agent.type},
            )
        )
        await db.commit()
        await db.refresh(agent)
        return AgentResponse.model_validate(agent)

    @staticmethod
    async def list_agents(db: AsyncSession) -> list[AgentResponse]:
        """List registered agents ordered by creation timestamp."""
        result = await db.execute(select(Agent).order_by(Agent.created_at.desc()))
        return [AgentResponse.model_validate(a) for a in result.scalars().all()]

    @staticmethod
    async def issue_credential(
        agent_id: uuid.UUID,
        label: str,
        actor: User,
        db: AsyncSession,
    ) -> AgentCredentialIssuedResponse:
        """Issue a new hashed least-privilege credential for an agent."""
        agent = await db.get(Agent, agent_id)
        if agent is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Agent not found",
            )

        raw_key, key_prefix, key_hash = generate_agent_key()
        cred = AgentCredential(
            credential_id=uuid.uuid4(),
            agent_id=agent_id,
            key_prefix=key_prefix,
            key_hash=key_hash,
            label=label,
            scopes=[REQUIRED_INGEST_SCOPE],
            is_active=True,
            created_by_user_id=actor.user_id,
        )
        db.add(cred)
        await db.flush()

        db.add(
            AuditLog(
                entity_type="agent_credential",
                entity_id=cred.credential_id,
                action="agent_credential_created",
                actor=actor.email,
                details={
                    "agent_id": str(agent_id),
                    "key_prefix": key_prefix,
                    "label": label,
                    "scopes": [REQUIRED_INGEST_SCOPE],
                },
            )
        )
        await db.commit()
        await db.refresh(cred)
        return AgentCredentialIssuedResponse(
            credential=AgentCredentialSummaryResponse.model_validate(cred),
            api_key=raw_key,
        )

    @staticmethod
    async def rotate_credential(
        agent_id: uuid.UUID,
        credential_id: uuid.UUID,
        actor: User,
        db: AsyncSession,
    ) -> AgentCredentialIssuedResponse:
        """Revoke an existing credential and atomically issue a replacement."""
        cred = await db.get(AgentCredential, credential_id)
        if cred is None or cred.agent_id != agent_id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Agent credential not found",
            )

        now = datetime.now(UTC)
        cred.is_active = False
        cred.revoked_at = now

        raw_key, key_prefix, key_hash = generate_agent_key()
        replacement = AgentCredential(
            credential_id=uuid.uuid4(),
            agent_id=agent_id,
            key_prefix=key_prefix,
            key_hash=key_hash,
            label=cred.label,
            scopes=list(cred.scopes),
            is_active=True,
            created_by_user_id=actor.user_id,
        )
        db.add(replacement)
        await db.flush()

        db.add(
            AuditLog(
                entity_type="agent_credential",
                entity_id=replacement.credential_id,
                action="agent_credential_rotated",
                actor=actor.email,
                details={
                    "agent_id": str(agent_id),
                    "previous_credential_id": str(credential_id),
                    "new_key_prefix": key_prefix,
                },
            )
        )
        await db.commit()
        await db.refresh(replacement)
        return AgentCredentialIssuedResponse(
            credential=AgentCredentialSummaryResponse.model_validate(replacement),
            api_key=raw_key,
        )

    @staticmethod
    async def revoke_credential(
        agent_id: uuid.UUID,
        credential_id: uuid.UUID,
        actor: User,
        db: AsyncSession,
    ) -> AgentCredentialSummaryResponse:
        """Revoke an active agent credential immediately."""
        cred = await db.get(AgentCredential, credential_id)
        if cred is None or cred.agent_id != agent_id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Agent credential not found",
            )
        if cred.is_active:
            cred.is_active = False
            cred.revoked_at = datetime.now(UTC)
            db.add(
                AuditLog(
                    entity_type="agent_credential",
                    entity_id=cred.credential_id,
                    action="agent_credential_revoked",
                    actor=actor.email,
                    details={"agent_id": str(agent_id), "key_prefix": cred.key_prefix},
                )
            )
            await db.commit()
            await db.refresh(cred)
        return AgentCredentialSummaryResponse.model_validate(cred)

    @staticmethod
    async def authenticate_agent_key(raw_key: str | None, db: AsyncSession) -> AgentCredential:
        """Validate an X-Agent-Key header and return the active AgentCredential."""
        if not raw_key or not raw_key.startswith(AGENT_KEY_PREFIX):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing or invalid agent API key",
            )

        digest = hash_agent_key(raw_key.strip())
        result = await db.execute(
            select(AgentCredential).where(AgentCredential.key_hash == digest)
        )
        cred = result.scalar_one_or_none()
        if cred is None or not cred.is_active or cred.revoked_at is not None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or revoked agent credential",
            )

        if REQUIRED_INGEST_SCOPE not in (cred.scopes or []):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Agent credential lacks required ingestion scope",
            )

        cred.last_used_at = datetime.now(UTC)
        await db.flush()
        return cred

    @staticmethod
    async def enforce_ingest_rate_limit(agent_id: uuid.UUID) -> None:
        """Enforce per-agent ingestion rate limiting via Redis or bounded fallback."""
        limit = settings.agent_ingest_rate_limit_per_minute
        window_ms = 60_000
        bucket = f"agent:rl:{hashlib.sha256(str(agent_id).encode('utf-8')).hexdigest()}"
        client = aioredis.from_url(
            settings.redis_url,
            decode_responses=True,
            encoding="utf-8",
            socket_connect_timeout=1.0,
            socket_timeout=1.0,
        )
        try:
            res = await client.eval(_AGENT_RL_LUA, 1, bucket, window_ms)
            count, pttl = int(res[0]), int(res[1])
            if count > limit:
                retry_after = max(1, (pttl + 999) // 1000)
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Agent ingestion rate limit exceeded",
                    headers={"Retry-After": str(retry_after)},
                )
        except HTTPException:
            raise
        except Exception as exc:
            logger.warning("Redis agent rate limiter unavailable: %s", exc)
            retry = _fallback_agent_rate_limit(bucket, limit, 60)
            if retry is not None:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Agent ingestion rate limit exceeded",
                    headers={"Retry-After": str(retry)},
                ) from None
        finally:
            await client.aclose()

