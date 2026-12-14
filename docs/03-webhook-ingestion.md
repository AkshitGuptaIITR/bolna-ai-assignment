# 03 · Webhook ingestion

**Status:** Done · **Depends on:** [02](02-data-model.md) · **Agents:** read the rules in [README.md](README.md) before you start.

## Summary

This doc adds `POST /webhooks/call-events`. It accepts one call-status event, stores it, and updates the call's current state. The same event can arrive any number of times and in any order, including many at once, and the final state is always the same.

Providers send more statuses than the brief's five. Every well-formed event is stored exactly as sent:
- **Known provider statuses** that mean one of the five are mapped to it, so `busy` and `no-answer` end the call as `failed`.
- **Statuses we don't recognize** are kept in the call's history, but don't change its state.
- **The call cycle stays intact:** a call's status is always one of the five.

**Out of scope:**
- reading a call's state or history, and the `settled` flag (doc 04)
- replaying already-recorded events after a new alias is added
- flagging anomalies, and detecting stuck calls (a later doc)
- webhook signature checks (a known gap)

## How it works

```
POST /webhooks/call-events
  1. Validate the payload (Pydantic). If malformed: 422, nothing stored.
  2. Map the provider's status to one of our five (domain.to_lifecycle), or None.
  3. In ONE transaction:
     a. INSERT the event with its raw status ... ON CONFLICT (event_id) DO NOTHING
        Nothing inserted: a duplicate. Compare it with the stored copy, log a warning
        if they differ, and respond "duplicate".
     b. Status not recognized: respond "recorded". The event is in the history;
        the call's state is unchanged.
     c. Upsert the calls row with the mapped status. The row is replaced only if the
        event outranks the current status, or ties with it and is later (doc 02).
        A row returned: "applied". Nothing returned: "stale".
  4. Respond 200 {"event_id", "call_id", "outcome"}.
  If the database fails: 503, nothing is half-written, and the provider retries safely.
```

| Outcome | Meaning |
|---|---|
| `applied` | Stored, and it's now the call's current state. A new call starts here. |
| `stale` | Stored, but the call was already further along (or a tie went to a later event). |
| `recorded` | Stored in the history, but its status isn't one we recognize, so the state is unchanged. |
| `duplicate` | Already stored, so nothing changed. |

| Provider sends | `call_events.status` (raw) | Used for `calls.status` |
|---|---|---|
| `completed` | `completed` | `completed` |
| `queued` | `queued` | `initiated` |
| `answered` | `answered` | `in-progress` |
| `busy`, `no-answer`, `canceled`, `cancelled` | as sent | `failed` |
| `No_Answer`, `IN PROGRESS` | as sent | `failed`, `in-progress` (case, `_` and spaces are ignored) |
| `hold` (not recognized) | `hold` | not used: outcome `recorded` |

## Decisions

| Topic | Decision | Why |
|---|---|---|
| Route path | `POST /webhooks/call-events` | Each request is one event in a call's history, and the name matches the `call_events` table and `GET /calls/{id}/events`. `/webhooks/` keeps provider callbacks apart from the read API, so signature checks can apply to the whole prefix. Rejected: `/webhooks/call-status`, which suggests one status per call; `/calls/{call_id}/events`, because providers post to one fixed URL and the `call_id` is in the body |
| Status code | 200 for applied, stale, recorded and duplicate; the body says which | All four were delivered successfully from the provider's side. Any non-2xx code makes it retry |
| Raw status vs lifecycle status | `call_events.status` stores the provider's status as sent (text, 1–64 characters). `calls.status` is always one of the five | Nothing a provider sends is rejected or lost, and the call cycle stays exactly the brief's five statuses. Same principle as doc 02: the log holds facts, `calls` holds conclusions |
| Provider aliases | `STATUS_ALIASES` in `domain.py` maps `queued` to `initiated`, `answered` to `in-progress`, and `busy`, `no-answer`, `canceled` and `cancelled` to `failed`. Matching ignores case, `_` and spaces | Common provider statuses move the call along the five-step lifecycle. Calls that end with `busy` reach a final status instead of looking stuck at `ringing`. It's an explicit list, never a guess |
| Unrecognized statuses | Stored and shown in the history; state unchanged; outcome `recorded`; WARNING log naming the status | We can't rank a status we don't understand. The log keeps it, so adding an alias later loses nothing |
| Validation | 422 only for malformed payloads: missing fields, IDs that are empty or over 255 characters, an empty or over-long status, timestamps without a timezone, metadata that isn't an object. Extra fields are ignored | A malformed payload means a broken integration, so failing loudly is right. Ignoring extra fields means a provider adding a field doesn't break us |
| Processing | Synchronous, inside the request; no queue | The work is three indexed statements at most, taking milliseconds. A queue is listed under "more time" |
| `timestamp` → `occurred_at` | Renamed in one place, `WebhookEvent.to_call_event()` | The API keeps the provider's field name; the rest of the code uses the clearer name from doc 02 |
| Layers | HTTP route → `CallEvent` (a plain dataclass) → repository (SQL) | The repository never imports API models, and each layer can be tested on its own |
| Comparing statuses | Python passes `lower_ranked()` and `same_ranked()` of the mapped status; Postgres compares under the row lock | Ranks live only in `domain.py` (CLAUDE.md, invariant 2) |
| Final tie-break | `event_id`s are compared with `COLLATE "C"`, byte by byte | The database's default sort order depends on its locale. Alpine's `en_US` sorts by byte, but glibc's `en_US` (Debian images, most managed Postgres) puts `'B'` after `'a'`. With `"C"`, the winner is the same on every database and matches Python's string order, which later tests use to predict the winner |
| Duplicate with a different payload | Still a `duplicate`, and the first copy wins. Log a warning. Compare in SQL | It's a provider bug and should be visible, not silent. jsonb equality ignores key order |
| Database failure | An exception handler turns `SQLAlchemyError` and `OSError` into 503 | The provider retries, and retries are safe because of duplicate handling |
| Logging | One INFO line per event with `event_id`, `call_id`, `status` and `outcome` as `extra` fields | Tier 3 adds a JSON formatter that prints these fields; no changes are needed here |

## Target layout (new and changed files)

```
app/domain.py                                + STATUS_ALIASES, to_lifecycle(), IngestOutcome, CallEvent
app/schemas.py                               + WebhookEvent, IngestResponse
migrations/versions/0003_raw_event_status.py call_events.status becomes plain text
app/repository.py                            ingest_event() and its three SQL statements
app/errors.py                                database_unavailable() exception handler
app/routes/webhooks.py                       POST /webhooks/call-events
app/main.py                                  + webhooks router, + exception handlers
tests/unit/test_domain.py                    + 3 mapping tests
tests/unit/test_schemas.py
tests/integration/test_schema.py             1 test replaced, 2 added
tests/integration/test_webhooks.py
```

---

## Phase 1: Status mapping and payload model

**Goal:** provider statuses map to our five, the request and response shapes exist, and both are unit-tested without a database.

**Files:** `app/domain.py`, `app/schemas.py`, `tests/unit/test_domain.py`, `tests/unit/test_schemas.py`

**Steps:**
1. Append the code below to `app/domain.py`. Add `from dataclasses import dataclass, field`, `from datetime import datetime` and `Any` (from `typing`) to its imports.
   ```python
   # Provider statuses that mean one of our five. Keys are normalized (see to_lifecycle).
   STATUS_ALIASES: Final[dict[str, CallStatus]] = {
       "queued": CallStatus.INITIATED,
       "answered": CallStatus.IN_PROGRESS,
       "busy": CallStatus.FAILED,
       "no-answer": CallStatus.FAILED,
       "canceled": CallStatus.FAILED,
       "cancelled": CallStatus.FAILED,
   }


   def to_lifecycle(raw_status: str) -> CallStatus | None:
       """Map a provider's status to one of our five, or None if we don't recognize it.

       Matching ignores case, surrounding spaces, and the difference between "-", "_" and " ".
       """
       key = raw_status.strip().lower().replace("_", "-").replace(" ", "-")
       if key in STATUS_ALIASES:
           return STATUS_ALIASES[key]
       try:
           return CallStatus(key)
       except ValueError:
           return None


   class IngestOutcome(StrEnum):
       APPLIED = "applied"  # stored, and now the call's current state
       STALE = "stale"  # stored, but the call was already further along
       RECORDED = "recorded"  # stored in the history; status not recognized, state unchanged
       DUPLICATE = "duplicate"  # already stored; nothing changed


   @dataclass(frozen=True, slots=True)
   class CallEvent:
       """One status event. `status` is exactly what the provider sent."""

       event_id: str
       call_id: str
       status: str
       occurred_at: datetime
       metadata: dict[str, Any] = field(default_factory=dict)

       @property
       def lifecycle_status(self) -> CallStatus | None:
           """Our lifecycle status for this event, or None if we don't recognize it."""
           return to_lifecycle(self.status)
   ```
2. Add these models to `app/schemas.py`:
   ```python
   class WebhookEvent(BaseModel):
       """A call-status webhook, exactly as the provider sends it."""

       model_config = ConfigDict(extra="ignore")  # providers add fields; don't break on them

       event_id: str = Field(min_length=1, max_length=255)
       call_id: str = Field(min_length=1, max_length=255)
       status: str = Field(min_length=1, max_length=64)  # any value; see domain.to_lifecycle
       timestamp: AwareDatetime  # rejects timestamps without a timezone
       metadata: dict[str, Any] = Field(default_factory=dict)

       def to_call_event(self) -> CallEvent:
           """The payload's `timestamp` becomes `occurred_at` here, and nowhere else."""
           return CallEvent(
               event_id=self.event_id,
               call_id=self.call_id,
               status=self.status,
               occurred_at=self.timestamp,
               metadata=self.metadata,
           )


   class IngestResponse(BaseModel):
       event_id: str
       call_id: str
       outcome: IngestOutcome
   ```
3. Add three tests to `tests/unit/test_domain.py`:
   - `test_lifecycle_statuses_map_to_themselves`: every `CallStatus` value maps to itself. `"Completed"`, `"IN_PROGRESS"` and `"in progress"` map to `COMPLETED`, `IN_PROGRESS` and `IN_PROGRESS`.
   - `test_provider_aliases_map_to_lifecycle_statuses`: `"queued"` and `"Queued"` map to `INITIATED`; `"answered"` maps to `IN_PROGRESS`; `"busy"`, `"no-answer"`, `"No_Answer"`, `"canceled"` and `"cancelled"` all map to `FAILED`.
   - `test_unrecognized_status_maps_to_none`: `"hold"` and `"   "` map to `None`.
4. Write `tests/unit/test_schemas.py`. Use the payload from the brief as a module-level `VALID` dict: `{"event_id": "evt_abc123", "call_id": "call_xyz", "status": "completed", "timestamp": "2024-01-15T10:30:00Z", "metadata": {}}`.

| Test | Does | Expects |
|---|---|---|
| `test_valid_payload_is_parsed` | `WebhookEvent.model_validate(VALID)` | `status == "completed"`; `timestamp.tzinfo` is not None |
| `test_metadata_defaults_to_empty` | `VALID` without `metadata` | `metadata == {}` |
| `test_extra_fields_are_ignored` | `VALID` plus `"provider": "twilio"` | parses without error |
| `test_unrecognized_status_is_accepted` | `VALID` with `status="hold"` | parses without error |
| `test_invalid_payloads_are_rejected` | parametrized over the 6 cases below | `ValidationError` |
| `test_to_call_event_renames_timestamp` | `.to_call_event()` | `occurred_at == timestamp`; the other fields are copied; `lifecycle_status is CallStatus.COMPLETED` |

The six invalid cases: `event_id` missing; `call_id=""`; `event_id="e" * 256`; `status=""`; `timestamp="2024-01-15T10:30:00"` (no timezone); `metadata=[1, 2]`.

**Verify:**
- `uv run pytest tests/unit -v` reports `19 passed`: 8 domain and 11 schema tests (the parametrized test counts as 6).
- `uv run ruff check .`, `uv run ruff format --check .` and `uv run mypy app` report no problems.

**Commit message:** `feat: add provider status mapping and webhook payload model`

---

## Phase 2: Raw status in the log

**Goal:** `call_events.status` accepts any provider status, while `calls.status` still accepts only the five.

**Files:** `migrations/versions/0003_raw_event_status.py`, `tests/integration/test_schema.py`

**Steps:**
1. Run `uv run alembic revision -m "raw event status" --rev-id 0003`. Replace the generated body with the snippet below, keeping the generated `Create Date` line. Remove the unused `import sqlalchemy as sa`.
2. In `tests/integration/test_schema.py`, replace `test_unknown_status_is_rejected` with the first test in the table below, then add the other two.

```python
"""Store the provider's raw status in call_events; calls keeps the five lifecycle statuses.

Revision ID: 0003
Revises: 0002
Create Date: <keep the generated value>

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute("ALTER TABLE call_events ALTER COLUMN status TYPE text")
    op.execute(
        """
        ALTER TABLE call_events ADD CONSTRAINT call_events_status_length
            CHECK (char_length(status) BETWEEN 1 AND 64)
        """
    )


def downgrade() -> None:
    """Downgrade schema. Fails if the log holds statuses outside the five, on purpose."""
    op.execute("ALTER TABLE call_events DROP CONSTRAINT call_events_status_length")
    op.execute("ALTER TABLE call_events ALTER COLUMN status TYPE call_status")
```

| Test | Does | Expects |
|---|---|---|
| `test_log_accepts_any_status` (replaces `test_unknown_status_is_rejected`) | `insert_event(engine, status="busy")` | no error |
| `test_calls_only_accept_lifecycle_statuses` | `event = await insert_event(engine, status="busy")`, then `insert_call(engine, event)` | `IntegrityError` matching `call_status_known` |
| `test_status_longer_than_64_is_rejected` | `insert_event(engine, status="s" * 65)` | `IntegrityError` matching `call_events_status_length` |

**Verify:**
- `docker compose up -d db`, then `uv run alembic upgrade head`. Afterwards, `uv run alembic current` prints `0003 (head)`.
- `docker compose exec db psql -U app -d calls -c "\d call_events"` shows `status` as `text` and lists `call_events_status_length`.
- `uv run alembic downgrade 0002`, then `uv run alembic upgrade head`. Both exit 0, provided the dev database holds no statuses outside the five.
- `uv run pytest` reports `30 passed`: 2 health, 9 schema, 8 domain and 11 payload-model tests.

**Commit message:** `feat: store the provider's raw status in call_events`

---

## Phase 3: The endpoint

**Goal:** `POST /webhooks/call-events` works end to end against the dev database.

**Files:** `app/repository.py`, `app/errors.py`, `app/routes/webhooks.py`, `app/main.py`

**Steps:**
1. Create `app/repository.py` from the snippet below. Copy the SQL exactly.
2. Create `app/errors.py` from the snippet below.
3. Create `app/routes/webhooks.py`: `router = APIRouter(tags=["webhooks"])` and `POST /webhooks/call-events` with `response_model=IngestResponse`. The handler takes `payload: WebhookEvent` and `engine: EngineDep`. It:
   - calls `outcome = await ingest_event(engine, payload.to_call_event())`
   - logs one INFO line, `"Webhook processed"`, with `extra={"event_id": ..., "call_id": ..., "status": payload.status, "outcome": outcome.value}`
   - returns `IngestResponse(event_id=..., call_id=..., outcome=outcome)`
4. In `app/main.py`, include `webhooks.router`. Register the handler for both exception types: `app.add_exception_handler(SQLAlchemyError, database_unavailable)` and `app.add_exception_handler(OSError, database_unavailable)`.

```python
# app/repository.py
"""All SQL lives here (CLAUDE.md), written out in full so it can be reviewed as SQL."""

import json
import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.domain import CallEvent, IngestOutcome, lower_ranked, same_ranked

logger = logging.getLogger(__name__)

# Invariant 1: the primary key decides what is a duplicate. RETURNING is empty for one.
INSERT_EVENT = text(
    """
    INSERT INTO call_events (event_id, call_id, status, occurred_at, metadata)
    VALUES (:event_id, :call_id, :status, :occurred_at, CAST(:metadata AS jsonb))
    ON CONFLICT (event_id) DO NOTHING
    RETURNING event_id
    """
)

# Only for duplicates: does the stored copy match the one that just arrived?
SAME_PAYLOAD = text(
    """
    SELECT call_id = :call_id
       AND status = :status
       AND occurred_at = :occurred_at
       AND metadata = CAST(:metadata AS jsonb)
    FROM call_events
    WHERE event_id = :event_id
    """
)

# Invariants 2 and 3: replace the current state only if the incoming event outranks it,
# or ties with it and is later. Postgres decides while holding the row lock.
# COLLATE "C" compares event_ids byte by byte, the same order as Python's str comparison,
# whatever locale the database was created with.
UPSERT_CALL = text(
    """
    INSERT INTO calls (call_id, status, status_occurred_at, status_event_id)
    VALUES (:call_id, :status, :occurred_at, :event_id)
    ON CONFLICT (call_id) DO UPDATE
    SET status = EXCLUDED.status,
        status_occurred_at = EXCLUDED.status_occurred_at,
        status_event_id = EXCLUDED.status_event_id,
        updated_at = now()
    WHERE calls.status = ANY(:lower_ranked)
       OR (calls.status = ANY(:same_ranked)
           AND (EXCLUDED.status_occurred_at, EXCLUDED.status_event_id COLLATE "C")
             > (calls.status_occurred_at, calls.status_event_id COLLATE "C"))
    RETURNING call_id
    """
)


async def ingest_event(engine: AsyncEngine, event: CallEvent) -> IngestOutcome:
    """Store one event and update its call's current state, in one transaction."""
    params: dict[str, Any] = {
        "event_id": event.event_id,
        "call_id": event.call_id,
        "status": event.status,  # raw, exactly as the provider sent it
        "occurred_at": event.occurred_at,
        "metadata": json.dumps(event.metadata),
    }
    lifecycle = event.lifecycle_status
    async with engine.begin() as conn:
        if (await conn.execute(INSERT_EVENT, params)).first() is None:
            if not (await conn.execute(SAME_PAYLOAD, params)).scalar_one():
                logger.warning(
                    "Duplicate event_id with a different payload; kept the first copy",
                    extra={"event_id": event.event_id, "call_id": event.call_id},
                )
            return IngestOutcome.DUPLICATE

        if lifecycle is None:
            logger.warning(
                "Unrecognized status recorded; call state unchanged",
                extra={
                    "event_id": event.event_id,
                    "call_id": event.call_id,
                    "status": event.status,
                },
            )
            return IngestOutcome.RECORDED

        upsert_params = params | {
            "status": lifecycle.value,  # calls.status is always one of the five
            "lower_ranked": [s.value for s in lower_ranked(lifecycle)],
            "same_ranked": [s.value for s in same_ranked(lifecycle)],
        }
        changed = (await conn.execute(UPSERT_CALL, upsert_params)).first()
    return IngestOutcome.APPLIED if changed else IngestOutcome.STALE
```

```python
# app/errors.py
import logging

from fastapi import Request
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)


async def database_unavailable(request: Request, exc: Exception) -> JSONResponse:
    """Infrastructure failure: return 503 so the provider retries (safe: invariant 1)."""
    logger.error(
        "Database unavailable during %s %s", request.method, request.url.path, exc_info=exc
    )
    return JSONResponse(status_code=503, content={"detail": "Database unavailable; retry later."})
```

**Verify:**
- ruff, ruff format and mypy report no problems.
- `uv run pytest` reports `30 passed`, the same as after Phase 2.
- Start Postgres with `docker compose up -d db`, run `uv run alembic upgrade head`, then start the API with `uv run uvicorn app.main:app --port 8000`. POST these to `http://localhost:8000/webhooks/call-events`, using curl from Git Bash or a JSON file with `curl.exe --data @event.json` in PowerShell:

  | POST | Expected `outcome` |
  |---|---|
  | the brief's example payload (`evt_abc123`, `call_xyz`, `completed`) | `applied` |
  | the same payload again | `duplicate` |
  | `evt_late`, `call_xyz`, `in-progress` | `stale` |
  | `evt_busy`, `call_busy`, `busy` | `applied` |
  | `evt_hold`, `call_busy`, `hold` | `recorded` |
- `docker compose exec db psql -U app -d calls -c "SELECT call_id, status FROM calls ORDER BY call_id"` shows `call_busy | failed` and `call_xyz | completed`. Stop the server.

**Commit message:** `feat: ingest call-status webhooks idempotently and in any order`

---

## Phase 4: Behaviour tests

**Goal:** the brief's two hard cases, duplicates and arrival order, plus concurrency and provider statuses, are proven through the real HTTP endpoint against a real Postgres.

**Files:** `tests/integration/test_webhooks.py`, `docs/README.md`, this doc

**Steps:**
1. Create `tests/integration/test_webhooks.py`. Start from the snippet below, then add the remaining tests from the table.
2. Change this doc's status to **Done**, both in its header and in [docs/README.md](README.md).

```python
# tests/integration/test_webhooks.py
import asyncio
import itertools
import logging
import random
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config import Settings
from tests.helpers import app_client, new_id

URL = "/webhooks/call-events"
T0 = datetime(2024, 1, 15, 10, 0, tzinfo=UTC)
# A full call: (status, seconds after T0).
LIFECYCLE = [("initiated", 0), ("ringing", 3), ("in-progress", 10), ("completed", 300)]


def payload(call_id: str, status: str, at: int, event_id: str | None = None) -> dict[str, Any]:
    return {
        "event_id": event_id or f"{call_id}_{status}",
        "call_id": call_id,
        "status": status,
        "timestamp": (T0 + timedelta(seconds=at)).isoformat(),
        "metadata": {},
    }


async def current_status(engine: AsyncEngine, call_id: str) -> str | None:
    async with engine.connect() as conn:
        result = await conn.execute(
            text("SELECT status FROM calls WHERE call_id = :c"), {"c": call_id}
        )
        return result.scalar_one_or_none()


async def stored_events(engine: AsyncEngine, call_id: str) -> int:
    async with engine.connect() as conn:
        result = await conn.execute(
            text("SELECT count(*) FROM call_events WHERE call_id = :c"), {"c": call_id}
        )
        return result.scalar_one()


async def test_every_arrival_order_gives_the_same_state(
    client: AsyncClient, engine: AsyncEngine
) -> None:
    """All 24 orders of a full call, each event delivered twice, end in the same state."""
    for order in itertools.permutations(LIFECYCLE):
        call_id = new_id("call")
        for status, at in order:
            for _ in range(2):
                response = await client.post(URL, json=payload(call_id, status, at))
                assert response.status_code == 200
        assert await current_status(engine, call_id) == "completed"
        assert await stored_events(engine, call_id) == 4


async def test_concurrent_deliveries_converge(client: AsyncClient, engine: AsyncEngine) -> None:
    """Every event of a call delivered twice, all at once, in a shuffled order."""
    rng = random.Random(42)
    for _ in range(10):
        call_id = new_id("call")
        deliveries = [payload(call_id, s, at) for s, at in LIFECYCLE] * 2
        rng.shuffle(deliveries)
        responses = await asyncio.gather(*(client.post(URL, json=p) for p in deliveries))
        outcomes = [r.json()["outcome"] for r in responses]
        assert all(r.status_code == 200 for r in responses)
        assert outcomes.count("duplicate") == 4
        assert await current_status(engine, call_id) == "completed"
        assert await stored_events(engine, call_id) == 4
```

| Test | Does | Expects |
|---|---|---|
| `test_every_arrival_order_gives_the_same_state` | (in the snippet) | |
| `test_concurrent_deliveries_converge` | (in the snippet) | |
| `test_first_event_creates_the_call` | POST `initiated` for a new call | 200, `outcome == "applied"`; `current_status == "initiated"` |
| `test_duplicate_is_acknowledged_and_stored_once` | POST the same payload twice | outcomes `applied`, then `duplicate`; both 200; `stored_events == 1` |
| `test_duplicate_with_different_payload_logs_a_warning` | POST `ringing` with `event_id=eid`, then `in-progress` with the same `eid`, using `caplog.at_level(logging.WARNING)` | second outcome is `duplicate`; a WARNING record with `record.event_id == eid` exists; `current_status == "ringing"` |
| `test_late_event_after_final_status_is_stale` | POST `completed`, then `in-progress` | outcomes `applied`, then `stale`; `current_status == "completed"`; `stored_events == 2` |
| `test_later_final_status_wins_a_tie` | for both orders of `failed` @200 s and `completed` @300 s, using a new call for each order | `current_status == "completed"` both times |
| `test_busy_ends_the_call_as_failed` | POST `ringing` @3 s, then `busy` @20 s | both `applied`; `current_status == "failed"`; selecting `status` from `call_events` for the busy event gives `"busy"` |
| `test_unrecognized_status_is_recorded_without_changing_state` | new call: POST `hold` @5 s, then `ringing` @3 s | outcomes `recorded`, then `applied`; after the first POST, `current_status is None`; at the end, `current_status == "ringing"` and `stored_events == 2` |
| `test_malformed_payload_is_rejected_and_not_stored` | POST a payload with the `timestamp` key removed | 422; `stored_events == 0` |
| `test_database_failure_returns_503` | `app_client(Settings(database_url="postgresql+asyncpg://x:x@127.0.0.1:1/x"))`, then POST a valid payload | 503 |

**Verify:**
- With Docker running, `uv run pytest -v` reports `41 passed`: 30 from before plus 11 new. A second run reports the same.
- `uv run pre-commit run --all-files` shows every hook as `Passed`.

**Commit message:** `test: prove ingestion handles duplicates, any arrival order and concurrency`

---

## Done when

- [ ] `POST /webhooks/call-events` returns 200 with `applied`, `stale`, `recorded` or `duplicate`; 422 for malformed input; 503 when the database is down.
- [ ] `busy` ends a call as `failed`, and an unrecognized status appears in the log without changing the call's state.
- [ ] `uv run pytest` reports 41 passed.
- [ ] ruff, mypy and pre-commit report no problems.
- [ ] Git history has four new commits, one per phase, each made by the user after review.

## Known gaps

- **No signature verification.** Anyone who can reach the endpoint can post events. Real providers sign their webhooks with HMAC.
- **The alias list is maintained by hand.** A provider status that isn't listed is recorded but doesn't move the call's state. After it's added to `STATUS_ALIASES`, events already received with that status need a replay, which isn't built yet.
- **A resend with a new `event_id` isn't a duplicate.** If a provider sends the same status again under a new `event_id`, both events are stored and the history shows the status twice. The state is still correct, because the two tie on rank and the later one wins. By the brief, a duplicate is the same event delivered twice, and `event_id` is what identifies an event.
- **A whitespace-only status is accepted.** `"   "` is 3 characters long, so it passes validation, maps to `None` and is stored with the outcome `recorded`. It should be rejected as malformed with a 422, for example with `str_strip_whitespace` or a pattern check on `WebhookEvent.status`. **Fixed in doc 04.**
- **A NUL character (`\u0000`) gets a 503 instead of a 422.** Postgres can't store NUL in `text` or `jsonb`. A payload with one in `event_id`, `call_id`, `status` or anywhere in `metadata` passes validation and fails on insert, and the 503 handler reports "Database unavailable". The provider retries an event that can never succeed, and the logs blame the database; nothing is stored. It should be rejected in `WebhookEvent` with a 422, starting from a failing test. **Fixed in doc 04.**
- **Downgrading migration 0003 fails** once the log holds statuses outside the five. That's deliberate.
- **No request size limit.** Very large `metadata` is accepted.
- **Processing is synchronous.** Under heavy bursts, a queue between receiving and processing would protect provider timeouts.
