from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine
from testcontainers.community.postgres import PostgresContainer

from app.config import Settings
from app.db import build_engine
from tests.helpers import app_client

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    """One throwaway Postgres for the whole test run, migrated to head."""
    with PostgresContainer("postgres:17-alpine", driver="asyncpg") as pg:
        url = pg.get_connection_url()
        cfg = Config(str(ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(ROOT / "migrations"))
        cfg.set_main_option("sqlalchemy.url", url)
        command.upgrade(cfg, "head")
        yield url


@pytest.fixture
async def client(database_url: str) -> AsyncIterator[AsyncClient]:
    """A fresh app for each test, so its engine lives on that test's event loop."""
    async with app_client(Settings(database_url=database_url)) as ac:
        yield ac


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    """Direct database access for tests that check the schema itself."""
    eng = build_engine(database_url)
    try:
        yield eng
    finally:
        await eng.dispose()
