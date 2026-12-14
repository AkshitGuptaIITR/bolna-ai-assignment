from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine


def build_engine(url: str) -> AsyncEngine:
    """Create an async SQLAlchemy engine for the given database URL."""
    # pool_pre_ping tests pooled connections before use so Postgres restarts don't break requests.
    return create_async_engine(url, pool_pre_ping=True)


def get_engine(request: Request) -> AsyncEngine:
    """Retrieve the AsyncEngine stored on the FastAPI app state."""
    # app.state is untyped; this annotation keeps mypy --strict happy.
    engine: AsyncEngine = request.app.state.engine
    return engine


EngineDep = Annotated[AsyncEngine, Depends(get_engine)]
