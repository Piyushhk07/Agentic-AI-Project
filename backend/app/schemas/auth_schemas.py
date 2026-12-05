"""Pydantic v2 schemas for authentication, refresh sessions, and RBAC user management."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class UserResponse(BaseModel):
    """Public user representation (never exposes password_hash)."""

    model_config = ConfigDict(from_attributes=True)

    user_id: uuid.UUID
    email: str
    display_name: str
    role: str
    account_status: str
    created_at: datetime
    updated_at: datetime
    last_login_at: datetime | None = None
    permissions: list[str] = Field(default_factory=list)


class UserListResponse(BaseModel):
    """Paginated list of users."""

    total: int
    skip: int
    limit: int
    items: list[UserResponse]


class LoginRequest(BaseModel):
    """Credentials for email/password login."""

    model_config = ConfigDict(str_strip_whitespace=True)

    email: str = Field(..., min_length=3, max_length=255)
    password: str = Field(..., min_length=1, max_length=256)


class TokenResponse(BaseModel):
    """Access token response paired with authenticated user info."""

    access_token: str
    token_type: str = "bearer"
    expires_in_seconds: int
    user: UserResponse


class RefreshRequest(BaseModel):
    """Optional JSON body fallback for refresh/logout when cookies are not used."""

    refresh_token: str | None = Field(default=None, min_length=16, max_length=512)


class UserCreateRequest(BaseModel):
    """Admin-only user provisioning request."""

    model_config = ConfigDict(str_strip_whitespace=True)

    email: str = Field(..., min_length=3, max_length=255)
    password: str = Field(..., min_length=10, max_length=256)
    display_name: str = Field(..., min_length=1, max_length=150)
    role: str = Field(default="VIEWER", pattern="^(ADMIN|OPERATOR|REVIEWER|VIEWER)$")


class UserRoleUpdateRequest(BaseModel):
    """Admin-only role assignment request."""

    role: str = Field(..., pattern="^(ADMIN|OPERATOR|REVIEWER|VIEWER)$")
    reason: str | None = Field(default=None, max_length=500)


class UserStatusUpdateRequest(BaseModel):
    """Admin-only account status update request."""

    account_status: str = Field(..., pattern="^(active|disabled|locked)$")
    reason: str | None = Field(default=None, max_length=500)


class AuthHealthResponse(BaseModel):
    """Non-sensitive authentication & rate-limiter health metrics."""

    login_success_count: int = 0
    login_failure_count: int = 0
    rate_limit_rejection_count: int = 0
    refresh_success_count: int = 0
    refresh_reuse_detection_count: int = 0
    revoked_sessions_count: int = 0
    redis_rate_limiter_healthy: bool = True
