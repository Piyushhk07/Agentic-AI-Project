"""Recovery actions and self-healing API routes."""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(prefix="/recovery", tags=["Recovery"])

