import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient

from app.config import Settings
from app.main import create_app


def new_id(prefix: str) -> str:
    """A unique ID, so tests that share one database never collide."""
    return f"{prefix}_{uuid.uuid4().hex}"


@asynccontextmanager
async def app_client(settings: Settings) -> AsyncIterator[AsyncClient]:
    """Run the real app in-process and yield an HTTP client for it.

    ASGITransport alone does not run startup and shutdown (the lifespan), so the engine
    would never exist. LifespanManager runs them.
    """
    app = create_app(settings)
    async with LifespanManager(app) as manager:
        transport = ASGITransport(app=manager.app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield client
