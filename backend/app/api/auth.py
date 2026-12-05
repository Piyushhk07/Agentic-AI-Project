"""Authentication API endpoints: login, refresh-token rotation, logout, /me, and /health."""

from __future__ import annotations

from urllib.parse import urlparse

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.dependencies import get_current_user, get_database_session
from app.core.rbac import ROLE_PERMISSIONS
from app.db.models.user import User
from app.schemas.auth_schemas import (
    AuthHealthResponse,
    LoginRequest,
    RefreshRequest,
    TokenResponse,
    UserResponse,
)
from app.services.auth.auth_service import AuthService, _to_user_response

router = APIRouter(prefix="/auth", tags=["auth"])


def _set_refresh_cookie(response: Response, raw_token: str) -> None:
    response.set_cookie(
        key=settings.auth_cookie_name,
        value=raw_token,
        httponly=True,
        secure=settings.auth_cookie_secure,
        samesite=settings.auth_cookie_samesite,  # type: ignore[arg-type]
        max_age=settings.refresh_token_expire_days * 86400,
        path=settings.auth_cookie_path,
        domain=settings.auth_cookie_domain,
    )


def _validate_cookie_csrf(request: Request) -> None:
    """Enforce Origin and Sec-Fetch-Site checks for cookie-authenticated endpoints."""
    sec_fetch_site = request.headers.get("sec-fetch-site")
    if sec_fetch_site and sec_fetch_site.strip().lower() == "cross-site":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cross-site cookie request rejected",
        )

    origin = request.headers.get("origin")
    if origin:
        if origin.strip() not in settings.allowed_origins:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Untrusted request origin",
            )
        return

    referer = request.headers.get("referer")
    if referer:
        parsed = urlparse(referer)
        ref_origin = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else ""
        if ref_origin not in settings.allowed_origins:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Untrusted request referer origin",
            )


@router.post("/login", response_model=TokenResponse, summary="Authenticate with email and password")
async def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: AsyncSession | None = Depends(get_database_session),
) -> TokenResponse:
    """Authenticate user, set HttpOnly refresh cookie, and return access JWT."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    client_ip = request.client.host if request.client else "unknown"
    token_resp, raw_refresh = await AuthService.login(
        email=payload.email,
        password=payload.password,
        client_ip=client_ip,
        db=db,
    )
    _set_refresh_cookie(response, raw_refresh)
    return token_resp


@router.post(
    "/refresh", response_model=TokenResponse, summary="Rotate refresh token and issue access JWT"
)
async def refresh(
    request: Request,
    response: Response,
    payload: RefreshRequest | None = None,
    refresh_cookie: str | None = Cookie(default=None, alias=settings.auth_cookie_name),
    db: AsyncSession | None = Depends(get_database_session),
) -> TokenResponse:
    """Validate CSRF origin, rotate refresh token, and detect token reuse."""
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable",
        )
    _validate_cookie_csrf(request)
    raw_token = refresh_cookie or (payload.refresh_token if payload else None)
    token_resp, new_refresh = await AuthService.refresh(raw_refresh_token=raw_token, db=db)
    _set_refresh_cookie(response, new_refresh)
    return token_resp


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke refresh session and clear cookie",
)
async def logout(
    request: Request,
    payload: RefreshRequest | None = None,
    refresh_cookie: str | None = Cookie(default=None, alias=settings.auth_cookie_name),
    db: AsyncSession | None = Depends(get_database_session),
) -> Response:
    """Validate CSRF origin, revoke active refresh token, and clear refresh cookie."""
    _validate_cookie_csrf(request)
    raw_token = refresh_cookie or (payload.refresh_token if payload else None)
    if db is not None:
        await AuthService.logout(raw_refresh_token=raw_token, db=db)
    resp = Response(status_code=status.HTTP_204_NO_CONTENT)
    resp.delete_cookie(
        key=settings.auth_cookie_name,
        path=settings.auth_cookie_path,
        domain=settings.auth_cookie_domain,
        secure=settings.auth_cookie_secure,
        httponly=True,
        samesite=settings.auth_cookie_samesite,  # type: ignore[arg-type]
    )
    return resp


@router.get("/me", response_model=UserResponse, summary="Return authenticated user profile")
async def get_me(current_user: User = Depends(get_current_user)) -> UserResponse:
    """Return authenticated user identity and effective RBAC permissions."""
    resp = _to_user_response(current_user)
    resp.permissions = sorted(ROLE_PERMISSIONS.get(current_user.role, frozenset()))
    return resp


@router.get(
    "/health", response_model=AuthHealthResponse, summary="Non-sensitive auth & rate-limiter health"
)
async def get_auth_health(
    db: AsyncSession | None = Depends(get_database_session),
) -> AuthHealthResponse:
    """Return aggregated auth & rate-limiter counts without exposing PII."""
    return await AuthService.get_auth_health(db)
