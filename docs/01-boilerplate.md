# 01 · Boilerplate: FastAPI + PostgreSQL + Docker

**Status:** Done · **Depends on:** nothing · **Agents:** read the rules in [README.md](README.md) before you start.

## Summary

This doc sets up an empty but fully working service:
- a FastAPI app with a health check that queries the database
- PostgreSQL 17, async SQLAlchemy and Alembic migrations
- Docker
- a pytest setup that runs against a real Postgres
- pre-commit hooks

When this doc is done:
- `docker compose up --build` starts Postgres, runs the migrations and serves the API on port 8000.
- `uv run pytest` passes.
- ruff, mypy and pre-commit report no problems.

**Out of scope:** database tables and the call-state data model, the webhook and call endpoints, structured logging, metrics, CI and a Makefile. Each comes in a later doc.

## Decisions

| Topic | Decision | Why |
|---|---|---|
| Python and dependencies | Python 3.13, managed by uv, with `uv.lock` committed | One tool installs both Python and the dependencies, and the lockfile makes builds repeatable |
| Database access | SQLAlchemy 2.0 async **Core** with asyncpg; no ORM models | The critical SQL stays explicit and readable (see CLAUDE.md) |
| Connection pool ("engine") | Created when the app starts up (FastAPI's lifespan hook), stored on `app.state`, closed on shutdown | Importing the app never opens connections, and tests can build an app that points at another database |
| Building the app | A `create_app(settings=None)` function, plus a module-level `app` | Uvicorn serves `app`; tests call `create_app` with their own settings |
| Configuration | pydantic-settings reads environment variables; the default URL points at the local Docker Postgres | Works with zero setup; a `.env` file is optional |
| Migrations | Alembic (async template), written by hand, starting with an empty `0001` baseline | Alembic is the standard tool; the empty baseline proves the migration pipeline works before any tables exist |
| Running migrations | A `migrate` service in compose that runs once; `api` starts only after it exits successfully | API containers never compete to run migrations, and a failed migration is easy to see |
| Health check | `GET /health` runs `SELECT 1` with a 2-second timeout and returns 200 or 503 | Proves the database connection works, and reports a problem instead of hanging |
| Container | Multi-stage build on `python:3.13-slim`, dependencies installed with uv, runs as a non-root user | Small image with no build tools at runtime, and safer by default |
| Development setup | Postgres in Docker; the app runs on the host with `uvicorn --reload` | Auto-reload inside Docker misses file changes made on Windows; reviewers still start everything with one compose command |
| Tests | pytest with pytest-asyncio; a real Postgres via testcontainers, migrated once per run; a fresh app for each test | CLAUDE.md rules out SQLite and mocks; a fresh app per test keeps its connections on that test's event loop |
| Line endings | `.gitattributes` forces LF | Development happens on Windows, but the containers run Linux |
| Pre-commit | Local hooks that run through `uv run`: ruff check, ruff format, mypy | Hooks use the exact tool versions pinned in `uv.lock` |

## Target layout

```
app/
  __init__.py
  config.py            Settings + get_settings()
  db.py                build_engine(), EngineDep
  main.py              create_app() + module-level `app`
  schemas.py           HealthResponse
  routes/__init__.py
  routes/health.py     GET /health
migrations/            Alembic: env.py, script.py.mako, versions/0001_baseline.py
tests/
  __init__.py
  conftest.py          Postgres container + client fixtures
  helpers.py           app_client()
  unit/__init__.py
  integration/__init__.py
  integration/test_health.py
.dockerignore  .env.example  .gitattributes  .gitignore  .pre-commit-config.yaml  .python-version
alembic.ini  compose.yaml  Dockerfile  pyproject.toml  uv.lock  README.md
```

---

## Phase 0: Project foundation

**Goal:** a uv project on Python 3.13, with every dependency installed and the tools configured.

**Files:** `pyproject.toml`, `uv.lock`, `.python-version`, `.gitattributes`, `.env.example`

**Steps:**
1. If there's no `.git` folder, run `git init`.
2. `uv init --bare --name call-state-service --python 3.13`, then `uv python pin 3.13`.
3. `uv add fastapi "uvicorn[standard]" "sqlalchemy[asyncio]" asyncpg alembic pydantic-settings`
4. `uv add --dev pytest pytest-asyncio httpx asgi-lifespan testcontainers ruff mypy pre-commit`
5. Append this to `pyproject.toml`:
   ```toml
   [tool.ruff]
   line-length = 100
   target-version = "py313"

   [tool.ruff.lint]
   select = ["E", "W", "F", "I", "B", "UP", "SIM", "ASYNC", "RUF"]

   [tool.mypy]
   strict = true
   plugins = ["pydantic.mypy"]

   [tool.pytest.ini_options]
   asyncio_mode = "auto"
   asyncio_default_fixture_loop_scope = "function"
   pythonpath = ["."]
   testpaths = ["tests"]
   ```
6. Create the two files below. `.gitignore` already exists: don't recreate or edit it.
   - `.gitattributes`: the single line `* text=auto eol=lf`
   - `.env.example`: the single line `DATABASE_URL=postgresql+asyncpg://app:app@localhost:5433/calls`

**Verify:**
- `uv run python --version` prints `Python 3.13.x`.
- `uv run python -c "import fastapi, sqlalchemy, asyncpg, alembic, pydantic_settings"` exits 0 with no output.
- `git status` lists the new files as untracked and does not list `.venv/`.

**Commit message:** `chore: bootstrap uv project with Python 3.13 and tooling config`

---

## Phase 1: App skeleton

**Goal:** a FastAPI app whose health check reports the database's status. Postgres isn't running yet, so at this point the check is *expected* to report it as unavailable.

**Files:** `app/__init__.py`, `app/config.py`, `app/db.py`, `app/schemas.py`, `app/routes/__init__.py`, `app/routes/health.py`, `app/main.py`

**Steps:**
1. `app/config.py`:
   - `Settings(BaseSettings)` with one field, `database_url: str = "postgresql+asyncpg://app:app@localhost:5433/calls"`, and `model_config = SettingsConfigDict(env_file=".env", extra="ignore")`
   - a `get_settings() -> Settings` function decorated with `@lru_cache`
2. `app/db.py` and `app/main.py`: copy the snippets below.
3. `app/schemas.py`: `HealthResponse(BaseModel)` with `status: Literal["ok", "degraded"]` and `database: Literal["ok", "unavailable"]`.
4. `app/routes/health.py`: `router = APIRouter(tags=["health"])` and a `GET /health` endpoint with `response_model=HealthResponse`. The handler takes `engine: EngineDep` and `response: Response`.
   - Inside `async with asyncio.timeout(2):`, open `engine.connect()` and execute `text("SELECT 1")`.
   - On success, return `HealthResponse(status="ok", database="ok")` with status 200.
   - Catch `(SQLAlchemyError, OSError)`. Log a warning with `exc_info=True`, set `response.status_code = 503`, and return `HealthResponse(status="degraded", database="unavailable")`. `OSError` covers refused connections, and `TimeoutError` is a subclass of it.
5. Always declare dependencies with `Annotated` aliases such as `EngineDep`, never as `param = Depends(...)` defaults. Ruff's B008 rule rejects the second form.

```python
# app/db.py
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine


def build_engine(url: str) -> AsyncEngine:
    # pool_pre_ping: test each pooled connection before use, so a Postgres restart doesn't break requests.
    return create_async_engine(url, pool_pre_ping=True)


def get_engine(request: Request) -> AsyncEngine:
    # app.state is untyped; this annotation keeps mypy --strict happy.
    engine: AsyncEngine = request.app.state.engine
    return engine


EngineDep = Annotated[AsyncEngine, Depends(get_engine)]
```

```python
# app/main.py
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.config import Settings, get_settings
from app.db import build_engine
from app.routes import health


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = build_engine(cfg.database_url)
        app.state.engine = engine
        try:
            yield
        finally:
            await engine.dispose()

    app = FastAPI(title="Call State Service", version="0.1.0", lifespan=lifespan)
    app.include_router(health.router)
    return app


app = create_app()
```

**Verify:**
- `uv run ruff check .`, `uv run ruff format --check .` and `uv run mypy app` all report no problems.
- Start `uv run uvicorn app.main:app --port 8000` in the background, then check:
  - `curl -i http://localhost:8000/health` returns `503` with `{"status":"degraded","database":"unavailable"}`.
  - `curl -i http://localhost:8000/docs` returns `200`.
- Stop the server.

**Commit message:** `feat: add FastAPI app factory with database health check`

---

## Phase 2: Postgres and Alembic

**Goal:** Postgres runs in Docker, migrations work in both directions, and the health check passes when the app runs on the host.

**Files:** `compose.yaml`, `alembic.ini`, `migrations/` (generated), `migrations/versions/0001_baseline.py`

**Steps:**
1. Create `compose.yaml` with only the `db` service:
   ```yaml
   name: call-state-service

   services:
     db:
       image: postgres:17-alpine
       environment:
         POSTGRES_USER: app
         POSTGRES_PASSWORD: app
         POSTGRES_DB: calls
       ports:
         - "5433:5432"
       healthcheck:
         test: ["CMD-SHELL", "pg_isready -U app -d calls"]
         interval: 2s
         timeout: 3s
         retries: 15
       volumes:
         - pgdata:/var/lib/postgresql/data

   volumes:
     pgdata:
   ```
2. `uv run alembic init -t async migrations`
3. In `alembic.ini`, delete the `sqlalchemy.url = ...` line. The URL comes from the settings instead.
4. In `migrations/env.py`:
   - Add `from app.config import get_settings` to the imports.
   - Replace everything from `config = context.config` down to and including `target_metadata = None` with the snippet below.
   - Keep the generated functions below that untouched.
   ```python
   config = context.config

   if config.config_file_name is not None:
       # Keep loggers that the app or the tests have already set up.
       fileConfig(config.config_file_name, disable_existing_loggers=False)

   # Tests set their own URL. Everywhere else it comes from the app settings (the DATABASE_URL env var).
   # "%" is escaped because Alembic's config parser treats it as interpolation.
   if not config.get_main_option("sqlalchemy.url"):
       config.set_main_option("sqlalchemy.url", get_settings().database_url.replace("%", "%%"))

   target_metadata = None  # migrations are written by hand; no autogenerate
   ```
5. In `migrations/script.py.mako`, update the typing so new revision files pass ruff: use `from collections.abc import Sequence` and `str | Sequence[str] | None` in place of `Union[...]`.
6. `uv run alembic revision -m "baseline" --rev-id 0001`. Leave `upgrade()` and `downgrade()` as `pass`. Set the module docstring to: *"Empty baseline. Proves the migration pipeline works; tables arrive in later design docs."*
7. Run `uv run ruff check --fix .` and `uv run ruff format .`, then fix anything that's left by hand.

**Verify:**
- `docker compose up -d db`. Within about 10 seconds, `docker compose ps` shows `db` as `healthy`.
- `uv run alembic upgrade head` exits 0, and `uv run alembic current` then prints `0001 (head)`.
- `uv run alembic downgrade base` and then `uv run alembic upgrade head` both exit 0.
- Run the app on the host as in Phase 1. `curl -i http://localhost:8000/health` returns `200` with `{"status":"ok","database":"ok"}`. Stop the server.
- ruff and mypy report no problems.

**Commit message:** `feat: add Postgres service and async Alembic with empty baseline`

---

## Phase 3: Containerize the API

**Goal:** one command builds the image, runs the migrations and serves the API.

**Files:** `Dockerfile`, `.dockerignore`, `compose.yaml`

**Steps:**
1. Create the `Dockerfile` below. In the `COPY --from=ghcr.io/astral-sh/uv:...` line, use the same version that `uv --version` prints locally.
   ```dockerfile
   FROM python:3.13-slim AS builder
   COPY --from=ghcr.io/astral-sh/uv:0.13.7 /uv /bin/uv
   ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
   WORKDIR /app
   COPY pyproject.toml uv.lock .python-version ./
   RUN uv sync --locked --no-dev --no-install-project
   COPY alembic.ini ./
   COPY migrations ./migrations
   COPY app ./app

   FROM python:3.13-slim
   RUN useradd --system --create-home app
   WORKDIR /app
   COPY --from=builder --chown=app:app /app /app
   ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
   USER app
   EXPOSE 8000
   CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
   ```
2. Create `.dockerignore` with these entries: `.git`, `.venv`, `**/__pycache__`, `.mypy_cache`, `.ruff_cache`, `.pytest_cache`, `.env`, `tests`, `docs`.
3. Replace `compose.yaml` with the full version below. The `db` service is unchanged.
   ```yaml
   name: call-state-service

   x-app: &app
     build: .
     environment:
       DATABASE_URL: postgresql+asyncpg://app:app@db:5432/calls

   services:
     db:
       image: postgres:17-alpine
       environment:
         POSTGRES_USER: app
         POSTGRES_PASSWORD: app
         POSTGRES_DB: calls
       ports:
         - "5433:5432"
       healthcheck:
         test: ["CMD-SHELL", "pg_isready -U app -d calls"]
         interval: 2s
         timeout: 3s
         retries: 15
       volumes:
         - pgdata:/var/lib/postgresql/data

     migrate:
       <<: *app
       command: ["alembic", "upgrade", "head"]
       depends_on:
         db:
           condition: service_healthy

     api:
       <<: *app
       ports:
         - "8000:8000"
       depends_on:
         migrate:
           condition: service_completed_successfully

   volumes:
     pgdata:
   ```

**Verify:**
- Run `docker compose down -v`, then `docker compose up --build -d`. The first command deletes the local dev database, which is safe here because it has no data yet.
- `docker compose ps -a` shows `db` as healthy, `migrate` as `Exited (0)` and `api` as running.
- `docker compose logs migrate` contains `Running upgrade  -> 0001`.
- `curl -i http://localhost:8000/health` returns `200` with `{"status":"ok","database":"ok"}`.
- `docker compose exec api whoami` prints `app`.
- Finish with `docker compose down`.

**Commit message:** `feat: containerize API with a one-shot migration service`

---

## Phase 4: Test harness

**Goal:** `uv run pytest` runs the real app against a real, freshly migrated Postgres.

**Files:** `tests/__init__.py`, `tests/unit/__init__.py`, `tests/integration/__init__.py`, `tests/conftest.py`, `tests/helpers.py`, `tests/integration/test_health.py`

**Steps:**
1. Create the three empty `__init__.py` files. They stop test files with the same name in `unit/` and `integration/` from clashing.
2. Create `tests/helpers.py` and `tests/conftest.py` from the snippets below.
3. Write two tests in `tests/integration/test_health.py`:
   - `test_health_ok(client)`: `GET /health` returns 200 with the body `{"status": "ok", "database": "ok"}`.
   - `test_health_reports_unavailable_database()`: use `app_client(Settings(database_url="postgresql+asyncpg://x:x@127.0.0.1:1/x"))`. `GET /health` returns 503 with the body `{"status": "degraded", "database": "unavailable"}`. This test doesn't use the container.

```python
# tests/helpers.py
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient

from app.config import Settings
from app.main import create_app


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
```

```python
# tests/conftest.py
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from httpx import AsyncClient
from testcontainers.community.postgres import PostgresContainer

from app.config import Settings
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
```

**Verify:**
- With Docker running, `uv run pytest -v` reports `2 passed`. A second run also reports `2 passed`.
- `uv run ruff check .` (which includes the tests) and `uv run mypy app` report no problems.

**Commit message:** `test: add pytest harness backed by a real Postgres container`

---

## Phase 5: Pre-commit and quickstart

**Goal:** formatting, lint and type problems can't reach a commit, and someone new can start the project from the README alone.

**Files:** `.pre-commit-config.yaml`, `README.md`, `docs/README.md`, this doc

**Steps:**
1. Create `.pre-commit-config.yaml` from the snippet below, then run `uv run pre-commit install`.
   ```yaml
   # Every hook runs through uv, so it uses the exact tool versions pinned in uv.lock.
   repos:
     - repo: local
       hooks:
         - id: ruff-check
           name: ruff check
           entry: uv run ruff check --fix
           language: system
           types: [python]
         - id: ruff-format
           name: ruff format
           entry: uv run ruff format
           language: system
           types: [python]
         - id: mypy
           name: mypy (app/)
           entry: uv run mypy app
           language: system
           types: [python]
           pass_filenames: false
   ```
2. Write `README.md` in under 40 lines with these sections:
   - a one-paragraph description of the service
   - **Prerequisites:** Docker and uv
   - **Run:** `docker compose up --build`, then open http://localhost:8000/docs and http://localhost:8000/health
   - **Develop:** `docker compose up -d db`, then `uv run alembic upgrade head`, then `uv run uvicorn app.main:app --reload`
   - **Test:** `uv run pytest` (Docker must be running)
   - **Checks:** `uv run pre-commit run --all-files`

   Add a line saying that design decisions and known gaps will be documented as the project grows.
3. Change this doc's status to **Done**, both in its header and in [docs/README.md](README.md).

**Verify:**
- `uv run pre-commit run --all-files` shows every hook as `Passed`.
- Starting from a clean state (`docker compose down -v`), following only the README's **Run** section gets a 200 response from `/health`.

**Commit message:** `chore: add pre-commit hooks and quickstart README`

---

## Done when

- [ ] From a clean clone, `docker compose up --build` serves a 200 response at `/health`.
- [ ] `uv run pytest` reports 2 passed.
- [ ] `uv run ruff check .`, `uv run ruff format --check .` and `uv run mypy app` report no problems.
- [ ] `uv run pre-commit run --all-files` passes.
- [ ] Git history has six commits, one per phase, each made by the user after review.

## Troubleshooting

- **In Windows PowerShell, `curl` is an alias for a different command.** Use `curl.exe` instead.
- **Port 5433 or 8000 is already in use.** Stop whatever is using it, often a locally installed Postgres. Don't change the compose ports without asking.
- **testcontainers can't reach Docker.** Check that Docker Desktop is running. If its cleanup container (Ryuk) fails to start, set `TESTCONTAINERS_RYUK_DISABLED=true` for that run.
- **Alembic can't import `app`.** Run it from the repo root, and check that `alembic.ini` contains `prepend_sys_path = .`.
