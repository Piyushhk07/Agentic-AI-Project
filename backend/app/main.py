"""FastAPI application entrypoint."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import api_router
from app.api.health import router as root_health_router
from app.core.config import settings
from app.services.prediction.shadow_prediction_service import ShadowPredictionService
from app.services.prediction.shadow_stream_worker import ShadowStreamWorker
from app.services.rca.rca_stream_worker import RcaStreamWorker


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Application startup and shutdown lifespan context."""
    settings.validate_security_configuration()
    ShadowPredictionService.load_model()
    worker: ShadowStreamWorker | None = None
    worker_task: asyncio.Task[None] | None = None
    rca_worker: RcaStreamWorker | None = None
    rca_task: asyncio.Task[None] | None = None

    if settings.shadow_prediction_enabled:
        worker = ShadowStreamWorker()
        app.state.shadow_worker = worker
        worker_task = asyncio.create_task(worker.run_loop())
    else:
        app.state.shadow_worker = None

    if settings.rca_enabled:
        rca_worker = RcaStreamWorker()
        app.state.rca_worker = rca_worker
        rca_task = asyncio.create_task(rca_worker.run_loop())
    else:
        app.state.rca_worker = None

    try:
        yield
    finally:
        for task in (worker_task, rca_task):
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        if worker is not None:
            await worker.close()
        if rca_worker is not None:
            await rca_worker.close()


app = FastAPI(
    title="Agentic AI Failure Prediction & Self-Healing Platform",
    description="Intelligent reliability and autonomous self-healing infrastructure for AI agents.",
    version="0.1.0",
    lifespan=lifespan,
)

# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=True,
    allow_methods=settings.cors_allow_methods,
    allow_headers=settings.cors_allow_headers,
)

# Mount root health check and versioned API router
app.include_router(root_health_router)
app.include_router(api_router)
