"""Evidence OS FastAPI application entrypoint."""
from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

from app.api.routes import analytics, auth, conflicts, conversations, documents, system, workspaces
from app.core.config import get_settings
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging, get_logger, request_id_var
from app.core.telemetry import configure_telemetry
from app.db.session import close_engines
from app.inference.ollama_gateway import get_ollama_gateway

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    configure_logging(settings.log_level)
    configure_telemetry(settings.otel_service_name, enabled=settings.otel_enabled)
    logger.info(
        "evidence_os_starting",
        env=settings.app_env,
        ollama_url=settings.ollama_base_url,
        ollama_no_cloud=settings.ollama_no_cloud,
    )
    if settings.ollama_prewarm_on_startup:
        await get_ollama_gateway().prewarm()
    yield
    await get_ollama_gateway().close()
    await close_engines()
    logger.info("evidence_os_stopped")


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="Evidence OS API",
        version="0.1.0",
        description="Evidence-first enterprise RAG platform running 100% locally via Ollama and PostgreSQL.",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "X-CSRF-Token", "X-Request-Id", "Idempotency-Key"],
    )

    @app.middleware("http")
    async def attach_request_id(request: Request, call_next):
        rid = request.headers.get("X-Request-Id") or uuid.uuid4().hex
        token = request_id_var.set(rid)
        try:
            response = await call_next(request)
            response.headers["X-Request-Id"] = rid
            return response
        finally:
            request_id_var.reset(token)

    register_exception_handlers(app)

    prefix = settings.api_prefix
    app.include_router(auth.router, prefix=prefix)
    app.include_router(workspaces.router, prefix=prefix)
    app.include_router(documents.router, prefix=prefix)
    app.include_router(conversations.router, prefix=prefix)
    app.include_router(conflicts.router, prefix=prefix)
    app.include_router(analytics.router, prefix=prefix)
    app.include_router(system.router, prefix=prefix)

    if settings.otel_enabled:
        FastAPIInstrumentor.instrument_app(app)

    return app


app = create_app()

