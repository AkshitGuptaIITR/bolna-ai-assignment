# Call State Service

FastAPI service that tracks telephony call state from webhook events, backed by PostgreSQL 17, async SQLAlchemy Core, and Alembic migrations.

## Prerequisites
- Docker
- uv

## Run
```bash
docker compose up --build
```
Then open http://localhost:8000/docs and http://localhost:8000/health.

## Develop
```bash
docker compose up -d db
uv run alembic upgrade head
uv run uvicorn app.main:app --reload
```

## Test
```bash
uv run pytest  # Docker must be running
```

## Checks
```bash
uv run pre-commit run --all-files
```

Design decisions and known gaps will be documented as the project grows.
