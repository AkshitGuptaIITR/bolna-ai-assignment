from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.config import Settings, get_settings
from app.db import build_engine
from app.errors import register_exception_handlers
from app.routes import calls, health, webhooks
from app.schemas import ErrorResponse


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build and configure the FastAPI application."""
    cfg = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = build_engine(cfg.database_url)
        app.state.engine = engine
        try:
            yield
        finally:
            await engine.dispose()

    app = FastAPI(
        title="Call State Service",
        version="0.1.0",
        lifespan=lifespan,
        responses={
            422: {"model": ErrorResponse, "description": "Validation error"},
            500: {"model": ErrorResponse, "description": "Internal server error"},
        },
    )
    app.state.settings = cfg
    app.include_router(health.router)
    app.include_router(webhooks.router)
    app.include_router(calls.router)
    register_exception_handlers(app)
    return app


app = create_app()
