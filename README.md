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

## API

| Endpoint | Returns |
|---|---|
| `POST /webhooks/call-events` | 200 with an `outcome`: `applied`, `stale`, `recorded` or `duplicate`. 422 for a malformed payload, 503 if the database is down |
| `GET /calls/{call_id}` | The call's `status`, when it first reached each status (`timeline`), and whether it has `settled`. 404 if no event names the call |
| `GET /calls/{call_id}/events` | Every stored event in the order it happened, with what the provider sent and when it reached us |
| `GET /health` | Whether the service and its database are up |

**`status` or `settled`?** `status` is what happened: `completed` means the call is over, even if earlier events are still on their way. `settled` means the record is complete: the call is final and no event has arrived for `SETTLE_WINDOW_SECONDS` (default 120). Show `status`, but wait for `settled: true` before billing, analytics or anything else that needs the full history. A late event turns `settled` back to `false` until the window passes again.

Try it with the API running, from Git Bash, macOS or Linux. `completed` arrives before `ringing`:

```bash
curl -X POST localhost:8000/webhooks/call-events -H 'Content-Type: application/json' \
  -d '{"event_id": "evt_2", "call_id": "call_demo", "status": "completed", "timestamp": "2024-01-15T10:05:00Z"}'
curl -X POST localhost:8000/webhooks/call-events -H 'Content-Type: application/json' \
  -d '{"event_id": "evt_1", "call_id": "call_demo", "status": "ringing", "timestamp": "2024-01-15T10:00:03Z"}'
curl localhost:8000/calls/call_demo
curl localhost:8000/calls/call_demo/events
```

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
