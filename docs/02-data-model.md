# 02 · Data model: call events and call state

**Status:** Done · **Depends on:** [01](01-boilerplate.md) · **Agents:** read the rules in [README.md](README.md) before you start.

> **Updated by [03](03-webhook-ingestion.md):** migration 0003 changes `call_events.status` to plain text, so the log stores the provider's raw status. `calls.status` still uses the `call_status` domain and is always one of the five.

## Summary

The service stores calls in two tables:

- **`call_events`** is an append-only log of every distinct event a provider has sent, stored exactly as the provider described it. It is the source of truth.
- **`calls`** has one row per call holding its current state. It is derived from `call_events` and can always be rebuilt from it.

In one sentence: **the log stores what the provider told us; the `calls` table stores what we concluded from it.**

This doc creates both tables, the status list in Python, and tests proving the database rejects bad data even if the application code has a bug.

**Out of scope:**
- the SQL that writes events and updates a call's state (doc 03, ingestion)
- the read queries and endpoints (doc 04)
- columns for flagging conflicting final statuses or stuck calls (a later doc)

## Schema

```mermaid
erDiagram
    call_events {
        text event_id PK
        text call_id
        call_status status
        timestamptz occurred_at
        jsonb metadata
        timestamptz received_at
    }
    calls {
        text call_id PK
        call_status status
        timestamptz status_occurred_at
        text status_event_id FK
        timestamptz first_seen_at
        timestamptz updated_at
    }
    calls ||--|{ call_events : "call_id (no foreign key)"
    call_events ||--o| calls : "status_event_id (foreign key)"
```

Notes on the less obvious columns:

- **`call_status`** is a Postgres *domain*: `text`, plus one named check that allows exactly the five statuses. Both tables use it.
- **`occurred_at`** holds the payload's `timestamp` field: when the provider says the event happened. Ordering uses this clock. The column isn't named `timestamp` because that's also a SQL type name.
- **`received_at`** is when *we* stored the event. It's for debugging delays and retries, never for ordering.
- **`status`, `status_occurred_at` and `status_event_id`** in `calls` describe the event that set the current status.
- **`first_seen_at`** is when the first event for the call reached us. **`updated_at`** is when the current state last changed.
- **No column stores a rank.** Ranks exist only in `app/domain.py`. See the next section for how the database still compares events.

### How events are compared without a stored rank

Doc 03 implements this. When an event arrives, Python looks up two lists in `app/domain.py`:
- the statuses the new event *outranks*, which it replaces outright
- the statuses it *ties* with, which it replaces only if it's later

Postgres then makes the decision in the same statement that writes the row, while holding the row lock:

```sql
WHERE calls.status = ANY(:lower_ranked)              -- the new event is further along
   OR (calls.status = ANY(:same_ranked)              -- a tie, e.g. completed vs failed:
       AND (EXCLUDED.status_occurred_at, EXCLUDED.status_event_id)
         > (calls.status_occurred_at, calls.status_event_id))  -- the later event wins
```

For example, an `in-progress` event replaces a call that's `initiated` or `ringing`. It ties only with another `in-progress` event, and it can never replace `completed`. This was checked against Postgres 17: every arrival order of a full lifecycle, with duplicates and with 8 simultaneous deliveries per call, ends in the same state.

## Decisions

| Topic | Decision | Why |
|---|---|---|
| Table shape | An append-only log (`call_events`) plus a current-state table (`calls`) | The log keeps the full history and is the source of truth. The `calls` table makes reading a call's state a single primary-key lookup, and gives the concurrency-safe update (doc 03) one row to lock |
| Keys | The provider's own `event_id` and `call_id` are the primary keys, stored as `text`. No generated surrogate IDs | The primary key on `event_id` *is* the duplicate check. A surrogate ID would add an index and nothing else. Provider IDs like `evt_abc123` aren't UUIDs, so they're stored as text |
| Status values | A domain `call_status`: `text` with one named `CHECK` | It's defined once and used by both tables. A Postgres `ENUM` would build in an ordering (`completed < failed`), which the business rules forbid. Changing the allowed values later takes one `ALTER DOMAIN` |
| Ranks | Never stored in the database. `app/domain.py` is their only home. For each event, Python passes in the statuses it outranks and the statuses it ties with | Rank values are defined in exactly one place. Adding a status anywhere in the lifecycle changes no stored data. Postgres still makes the comparison atomically, so concurrency safety is unchanged |
| Foreign keys | `calls.status_event_id` references `call_events.event_id`. Nothing in `call_events` references `calls` | The `calls` row must always point at a real event. The log must never depend on `calls`, which can be emptied and rebuilt |
| Two clocks | `occurred_at` (the provider's time) and `received_at` (ours) | Ordering follows when things happened. Arrival time helps when debugging delays and retries |
| Constraint names | Every constraint gets an explicit name | Error messages and tests refer to a stable name such as `call_events_pkey` |
| Index | `call_events (call_id, occurred_at)` | Every read filters by call, and a call's history comes back already sorted |
| Migration style | Raw SQL with one `op.execute()` per statement | asyncpg runs only one statement per call, and the migration reads exactly like the SQL you'd type into psql |
| Test isolation | Each test generates unique IDs; nothing is cleaned up between tests | All tests share one database. Unique IDs keep them independent, and later they can run in parallel |

## Target layout (new and changed files)

```
app/domain.py                                  CallStatus, STATUS_RANK, is_terminal(), lower_ranked(), same_ranked()
migrations/versions/0002_create_call_tables.py
tests/conftest.py                              + engine fixture
tests/helpers.py                               + new_id()
tests/unit/test_domain.py
tests/integration/test_schema.py
```

---

## Phase 1: Status list and ranks

**Goal:** the five statuses and their lifecycle ranks exist in one place, `app/domain.py`, with unit tests.

**Files:** `app/domain.py`, `tests/unit/test_domain.py`

**Steps:**
1. Create `app/domain.py` from the snippet below.
2. Write five tests in `tests/unit/test_domain.py`:
   - `test_every_status_has_a_rank`: `set(STATUS_RANK) == set(CallStatus)`.
   - `test_ranks_follow_the_lifecycle`: the ranks run initiated < ringing < in-progress < completed, and completed == failed.
   - `test_only_completed_and_failed_are_terminal`: `is_terminal()` returns True for exactly those two statuses.
   - `test_lower_ranked_lists_earlier_statuses`: `lower_ranked(IN_PROGRESS) == [INITIATED, RINGING]`, and `lower_ranked(INITIATED) == []`.
   - `test_final_statuses_tie_with_each_other`: `same_ranked(COMPLETED) == same_ranked(FAILED) == [COMPLETED, FAILED]`, and `same_ranked(RINGING) == [RINGING]`.

```python
# app/domain.py
"""Call lifecycle rules. Pure Python: no I/O, no database."""

from enum import StrEnum
from typing import Final


class CallStatus(StrEnum):
    INITIATED = "initiated"
    RINGING = "ringing"
    IN_PROGRESS = "in-progress"
    COMPLETED = "completed"
    FAILED = "failed"


TERMINAL_RANK: Final = 4

# A higher rank means further along the lifecycle. Completed and failed share the top rank
# because both are final. A tie goes to the later occurred_at, then the larger event_id
# (CLAUDE.md, invariant 2).
STATUS_RANK: Final[dict[CallStatus, int]] = {
    CallStatus.INITIATED: 1,
    CallStatus.RINGING: 2,
    CallStatus.IN_PROGRESS: 3,
    CallStatus.COMPLETED: TERMINAL_RANK,
    CallStatus.FAILED: TERMINAL_RANK,
}


def is_terminal(status: CallStatus) -> bool:
    """True if no later event can move the call past this status."""
    return STATUS_RANK[status] == TERMINAL_RANK


# The two lists below let Postgres compare events without storing any rank (see "Schema").
def lower_ranked(status: CallStatus) -> list[CallStatus]:
    """Statuses that an event with this status replaces outright: earlier in the lifecycle."""
    return [s for s in CallStatus if STATUS_RANK[s] < STATUS_RANK[status]]


def same_ranked(status: CallStatus) -> list[CallStatus]:
    """Statuses this status ties with, itself included. A tie goes to the later event."""
    return [s for s in CallStatus if STATUS_RANK[s] == STATUS_RANK[status]]
```

**Verify:**
- `uv run pytest tests/unit -v` reports `5 passed`.
- `uv run ruff check .`, `uv run ruff format --check .` and `uv run mypy app` report no problems.

**Commit message:** `feat: add call status list and lifecycle ranks`

---

## Phase 2: Migration for both tables

**Goal:** `alembic upgrade head` creates the domain, both tables and the index, and `downgrade` removes them cleanly.

**Files:** `migrations/versions/0002_create_call_tables.py`

**Steps:**
1. Run `uv run alembic revision -m "create call tables" --rev-id 0002`.
2. Replace the generated file's body with the snippet below. Keep the generated `Create Date` line. Remove the unused `import sqlalchemy as sa`.
3. Copy the SQL exactly, including the constraint names. Tests in Phase 3 look for those names.

```python
"""Create call_events (append-only event log) and calls (current state per call).

Revision ID: 0002
Revises: 0001
Create Date: <keep the generated value>

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# asyncpg runs one SQL statement per call, so each statement gets its own op.execute().


def upgrade() -> None:
    """Upgrade schema."""
    op.execute(
        """
        CREATE DOMAIN call_status AS text
            CONSTRAINT call_status_known
            CHECK (VALUE IN ('initiated', 'ringing', 'in-progress', 'completed', 'failed'))
        """
    )
    op.execute(
        """
        CREATE TABLE call_events (
            event_id    text        NOT NULL,
            call_id     text        NOT NULL,
            status      call_status NOT NULL,
            occurred_at timestamptz NOT NULL,
            metadata    jsonb       NOT NULL DEFAULT '{}',
            received_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT call_events_pkey PRIMARY KEY (event_id),
            CONSTRAINT call_events_event_id_length
                CHECK (char_length(event_id) BETWEEN 1 AND 255),
            CONSTRAINT call_events_call_id_length
                CHECK (char_length(call_id) BETWEEN 1 AND 255),
            CONSTRAINT call_events_metadata_is_object
                CHECK (jsonb_typeof(metadata) = 'object')
        )
        """
    )
    op.execute(
        """
        CREATE INDEX call_events_call_id_occurred_at_idx
            ON call_events (call_id, occurred_at)
        """
    )
    op.execute(
        """
        CREATE TABLE calls (
            call_id            text        NOT NULL,
            status             call_status NOT NULL,
            status_occurred_at timestamptz NOT NULL,
            status_event_id    text        NOT NULL,
            first_seen_at      timestamptz NOT NULL DEFAULT now(),
            updated_at         timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT calls_pkey PRIMARY KEY (call_id),
            CONSTRAINT calls_status_event_fk
                FOREIGN KEY (status_event_id) REFERENCES call_events (event_id)
        )
        """
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP TABLE calls")
    op.execute("DROP TABLE call_events")
    op.execute("DROP DOMAIN call_status")
```

**Verify:**
- `docker compose up -d db`, then `uv run alembic upgrade head`. Afterwards, `uv run alembic current` prints `0002 (head)`.
- `docker compose exec db psql -U app -d calls -c "\d call_events"` lists the six columns, `call_events_pkey`, the three checks and `call_events_call_id_occurred_at_idx`.
- `docker compose exec db psql -U app -d calls -c "\d calls"` lists the six columns, `calls_pkey` and `calls_status_event_fk`.
- `uv run alembic downgrade 0001`, then `docker compose exec db psql -U app -d calls -c "\dt"` lists only `alembic_version`. Run `uv run alembic upgrade head` again afterwards.
- `uv run pytest` reports `7 passed`: the 2 health tests and the 5 domain tests.

**Commit message:** `feat: add call_events and calls tables`

---

## Phase 3: Schema tests

**Goal:** tests prove that the database itself rejects bad data: duplicates, unknown statuses, blank IDs, malformed metadata and references to events that don't exist.

**Files:** `tests/conftest.py`, `tests/helpers.py`, `tests/integration/test_schema.py`, `docs/README.md`, this doc

**Steps:**
1. In `tests/helpers.py`, add:
   ```python
   import uuid


   def new_id(prefix: str) -> str:
       """A unique ID, so tests that share one database never collide."""
       return f"{prefix}_{uuid.uuid4().hex}"
   ```
2. In `tests/conftest.py`, add an `engine` fixture (import `build_engine` from `app.db` and `AsyncEngine` from `sqlalchemy.ext.asyncio`):
   ```python
   @pytest.fixture
   async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
       """Direct database access for tests that check the schema itself."""
       eng = build_engine(database_url)
       try:
           yield eng
       finally:
           await eng.dispose()
   ```
3. Create `tests/integration/test_schema.py`. Start from the snippet below, then add the remaining tests from the table.
4. Change this doc's status to **Done**, both in its header and in [docs/README.md](README.md).

```python
# tests/integration/test_schema.py
import json
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.domain import CallStatus
from tests.helpers import new_id

INSERT_EVENT = text(
    """
    INSERT INTO call_events (event_id, call_id, status, occurred_at, metadata)
    VALUES (:event_id, :call_id, :status, :occurred_at, CAST(:metadata AS jsonb))
    """
)
INSERT_CALL = text(
    """
    INSERT INTO calls (call_id, status, status_occurred_at, status_event_id)
    VALUES (:call_id, :status, :status_occurred_at, :status_event_id)
    """
)


async def insert_event(engine: AsyncEngine, **overrides: Any) -> dict[str, Any]:
    """Insert one event in its own transaction; return the values used."""
    row = {
        "event_id": new_id("evt"),
        "call_id": new_id("call"),
        "status": CallStatus.INITIATED.value,
        "occurred_at": datetime.now(UTC),
        "metadata": json.dumps({}),
    } | overrides
    async with engine.begin() as conn:
        await conn.execute(INSERT_EVENT, row)
    return row


async def insert_call(engine: AsyncEngine, event: dict[str, Any], **overrides: Any) -> None:
    """Insert a calls row whose current state is the given event."""
    row = {
        "call_id": event["call_id"],
        "status": event["status"],
        "status_occurred_at": event["occurred_at"],
        "status_event_id": event["event_id"],
    } | overrides
    async with engine.begin() as conn:
        await conn.execute(INSERT_CALL, row)


async def test_duplicate_event_id_is_rejected(engine: AsyncEngine) -> None:
    first = await insert_event(engine)
    with pytest.raises(IntegrityError, match="call_events_pkey"):
        await insert_event(engine, event_id=first["event_id"])
```

| Test | Does | Expects |
|---|---|---|
| `test_duplicate_event_id_is_rejected` | (in the snippet) | `IntegrityError` matching `call_events_pkey` |
| `test_every_call_status_is_accepted` | `insert_event` once for each `CallStatus`, passing `status=s.value` | no error |
| `test_unknown_status_is_rejected` | `insert_event(engine, status="busy")` | `IntegrityError` matching `call_status_known` |
| `test_blank_event_id_is_rejected` | `insert_event(engine, event_id="")` | `IntegrityError` matching `call_events_event_id_length` |
| `test_metadata_must_be_a_json_object` | `insert_event(engine, metadata=json.dumps([1, 2]))` | `IntegrityError` matching `call_events_metadata_is_object` |
| `test_call_points_at_its_event` | `insert_event`, then `insert_call`, then select `first_seen_at` and `updated_at` for that call | no error; both are not null |
| `test_call_cannot_point_at_a_missing_event` | `insert_event`, then `insert_call(..., status_event_id=new_id("evt"))` | `IntegrityError` matching `calls_status_event_fk` |

**Verify:**
- With Docker running, `uv run pytest -v` reports `14 passed`: 2 health, 5 domain and 7 schema tests. A second run reports the same.
- `uv run pre-commit run --all-files` shows every hook as `Passed`.

**Commit message:** `test: prove the schema rejects invalid call data`

---

## Done when

- [ ] `uv run alembic upgrade head` on a fresh database reaches `0002`, and `downgrade 0001` followed by `upgrade head` works.
- [ ] `uv run pytest` reports 14 passed.
- [ ] ruff, mypy and pre-commit report no problems.
- [ ] Git history has three new commits, one per phase, each made by the user after review.

## Changing statuses later

- **Adding a status anywhere in the lifecycle** (`queued`, `answered`, `busy`, `no-answer`, …): add it to `CallStatus` and `STATUS_RANK`, plus a migration that runs `ALTER DOMAIN call_status` to allow the new value. No stored data changes.
- **Changing which status wins** (for example, `failed` beats `completed`): the stored current state of some calls may now be wrong. Rebuild `calls` from `call_events`. That's one SQL statement, and the log itself is never touched.

## Scale notes and known gaps

- **Writes are cheap.** Every write is a primary-key lookup. The columns that change in `calls` aren't indexed, so Postgres can update those rows in place without touching any index (a "HOT" update).
- **Duplicates are detected by `event_id` alone.** Once several providers send events, their IDs could collide, so the duplicate key should become `(provider, event_id)`.
- **`call_events` grows forever.** At scale it would be partitioned by month on `received_at`, with a retention policy. Deleting old events would also need an index on `calls.status_event_id`.
- **The raw payload isn't stored.** Fields the brief doesn't define are dropped. Storing the raw body would help once there are per-provider adapters.
