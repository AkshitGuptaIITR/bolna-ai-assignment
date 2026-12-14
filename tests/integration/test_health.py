from httpx import AsyncClient

from app.config import Settings
from tests.helpers import app_client


async def test_health_ok(client: AsyncClient) -> None:
    """GET /health returns 200 when the database is reachable."""
    response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


async def test_health_reports_unavailable_database() -> None:
    """GET /health returns 503 when the database cannot be reached."""
    settings = Settings(database_url="postgresql+asyncpg://x:x@127.0.0.1:1/x")
    async with app_client(settings) as client:
        response = await client.get("/health")
    assert response.status_code == 503
    assert response.json() == {"status": "degraded", "database": "unavailable"}
