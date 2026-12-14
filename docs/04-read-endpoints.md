# 04 · Read endpoints: call state and history

**Status:** Done · **Depends on:** [03](03-webhook-ingestion.md) · **Agents:** read the rules in [README.md](README.md) before you start.

## Summary

This doc adds the two read endpoints, which complete the brief's four must-haves:

- **`GET /calls/{call_id}`** returns the call's current status, when it first reached each status, and whether it has **settled**.
- **`GET /calls/{call_id}/events`** returns every stored event, in the order they happened.

Phase 1 first closes two validation gaps from doc 03. A NUL character currently gets a 503, and a status of only spaces gets stored. After the fix, both get a 422.

After Phase 4 the core is complete, and you tag `v1-core`.

**Out of scope:**
- listing or searching calls
- Hypothesis property tests and CI (tier 2)
- metrics and JSON logs (tier 3)
- flags for conflicting final statuses, stuck-call detection, a notification when a call settles, HMAC signatures (tier 4)

## How it works

```
GET /calls/{call_id}   and   GET /calls/{call_id}/events
  1. Validate call_id: 1–255 characters, no NUL. If invalid: 422.
  2. ONE SQL statement reads every event for the call, the call's status from `calls`,
     and the database's clock. One statement sees one snapshot.
  3. No rows: 404. No event has named this call.
  4. domain.py orders the history, builds the timeline and decides `settled`.
```

| Field | Answers | Comes from |
|---|---|---|
| `status` | What happened to the call? | `calls.status`, decided by the write path (doc 03) |
| `timeline` | When did the call first reach each status? | the earliest `occurred_at` among the events that map to that status |
| `settled` | Is the record complete enough to act on? | the status is final, and no event has reached us for `SETTLE_WINDOW_SECONDS` |

The brief's call, with `completed` arriving first and `in-progress` not yet arrived:

```json
GET /calls/call_xyz
{
  "call_id": "call_xyz",
  "status": "completed",
  "settled": false,
  "timeline": {
    "initiated": "2024-01-15T10:00:00Z",
    "ringing": "2024-01-15T10:00:03Z",
    "in-progress": null,
    "completed": "2024-01-15T10:05:00Z",
    "failed": null
  },
  "event_count": 3,
  "last_event_received_at": "2026-12-14T14:00:04.912148Z"
}

GET /calls/call_xyz/events      (first of three shown; it arrived last)
{
  "call_id": "call_xyz",
  "events": [
    {
      "event_id": "evt_1",
      "status": "initiated",
      "lifecycle_status": "initiated",
      "occurred_at": "2024-01-15T10:00:00Z",
      "received_at": "2026-12-14T14:00:04.912148Z",
      "metadata": {}
    },
    ...
  ]
}
```

| Request | Response |
|---|---|
| a call no event has named | 404 on both endpoints |
| a call seen only with unrecognized statuses, such as `hold` | 200, `status: null`, `settled: false`, every timeline value null; `/events` lists the events |
| a `call_id` containing NUL (`%00`) | 422 |
| the database is down | 503 |

**The rule for API consumers:** show `status`. Before doing work that needs the full history, such as billing or analytics, wait for `settled: true`.

## Decisions

| Topic | Decision | Why |
|---|---|---|
| Where `status` comes from | `calls.status`, as stored | The write path already decided it, under the row lock. Reads never reapply the ordering rule, so the rule has one implementation. Rejected: recomputing the status from events on every read |
| One statement | `READ_CALL` reads the events, the `calls` status and `now()` in one `SELECT ... LEFT JOIN` | A statement sees one snapshot, so the status always matches the history next to it. Two statements could each see a different side of a commit. Rejected: a `REPEATABLE READ` transaction, which works but needs isolation settings; one statement needs none |
| Unknown call | 404 on both endpoints | No event names it, so as far as we know it doesn't exist |
| Only unrecognized statuses | 200 with `status: null`; the events appear in `/events` | We know the call exists; we just can't place it in the lifecycle (agreed in CLAUDE.md) |
| Timeline | All five statuses are keys. Each value is the earliest `occurred_at` among the events that map to it, or null. Built in Python | "When it reached each status" means the first time. A fixed shape is easier for clients. Aliases live only in `domain.py`. Stale events count, since a late `ringing` still happened. A call with both final statuses shows both times, and `status` says which one won |
| History order | `occurred_at`, then rank, then `event_id`. Unrecognized statuses count as rank 0. Built in Python | Providers often send whole-second timestamps, and rank keeps `initiated` before `ringing` when they tie. Arrival order stays visible through `received_at` |
| `settled` | Final status, and the database's `now()` minus the last `received_at` is at least the window | Answers "can more events still arrive?", so it uses arrival time. Computed on every read: no background job, and never out of date |
| Clock for `settled` | The database's `now()`, read in the same statement | `received_at` comes from the database's clock. Comparing it with the app's clock adds skew; Docker Desktop's VM clock can drift from the host's |
| Duplicates and `settled` | A duplicate doesn't restart the window | A duplicate isn't stored and carries nothing new |
| Settle window | `SETTLE_WINDOW_SECONDS`, default 120, at least 0. Routes read it through `app.state.settings` | Tests build apps with different windows (0 and 3600 s) without touching environment variables. A negative window fails at startup |
| Event fields | Raw `status`, `lifecycle_status`, `occurred_at`, `received_at`, `metadata` | Shows what the provider sent next to what we concluded. `received_at` makes out-of-order arrival visible |
| NUL | The pattern `^[^\x00]*$` on `event_id`, `call_id`, `status` and the `call_id` path parameter. A recursive check on `metadata`, keys included | Postgres can't store NUL in `text` or `jsonb`, or compare against it, so without the check the request ends in a 503 and the provider retries forever |
| Blank status | Rejected if it has no non-space character. Otherwise kept exactly as sent, spaces included | Stripping it would break "stored exactly as sent" (doc 03) |
| Timestamps | Returned in UTC with a `Z` | asyncpg returns `timestamptz` in UTC. A test pins this down (invariant 6) |

## Target layout (new and changed files)

```
app/schemas.py                       + NO_NUL, contains_nul(), 2 validators, 3 response models
app/domain.py                        + StoredEvent, CallSnapshot, history_order(), timeline(), is_settled()
app/config.py                        + settle_window_seconds, app_settings(), SettingsDep
app/repository.py                    + READ_CALL, read_call()
app/routes/calls.py                  GET /calls/{call_id}, GET /calls/{call_id}/events
app/main.py                          + app.state.settings, + calls router
.env.example                         + SETTLE_WINDOW_SECONDS=120
tests/unit/test_schemas.py           + 7 invalid cases, + 2 tests
tests/unit/test_domain.py            + 3 tests (6 with parameters)
tests/unit/test_config.py            3 tests
tests/integration/test_webhooks.py   + 1 test
tests/integration/test_calls.py      10 tests
README.md                            + API section
```

---

## Phase 1: Reject NUL and blank statuses (test first)

**Goal:** a NUL character anywhere in a webhook, or a status of only spaces, gets a 422 and nothing is stored. Today NUL gets a 503, and a blank status is stored as `recorded` (doc 03, known gaps).

**Files:** `tests/unit/test_schemas.py`, `tests/integration/test_webhooks.py`, `app/schemas.py`

**Steps:**
1. Write the tests first. In `tests/unit/test_schemas.py`, add these 7 cases at the end of `test_invalid_payloads_are_rejected`'s parameter list:
   ```python
   (pytest.param({**VALID, "status": "   "}, id="blank_status"),)
   (pytest.param({**VALID, "event_id": "evt\x00abc"}, id="nul_in_event_id"),)
   (pytest.param({**VALID, "call_id": "call\x00xyz"}, id="nul_in_call_id"),)
   (pytest.param({**VALID, "status": "ring\x00ing"}, id="nul_in_status"),)
   (pytest.param({**VALID, "metadata": {"note": "a\x00b"}}, id="nul_in_metadata_value"),)
   (pytest.param({**VALID, "metadata": {"sip": {"x\x00": 1}}}, id="nul_in_nested_key"),)
   (pytest.param({**VALID, "metadata": {"tags": ["ok", "b\x00d"]}}, id="nul_in_metadata_list"),)
   ```
2. Add two tests to the same file, after `test_unrecognized_status_is_accepted`:

   | Test | Does | Expects |
   |---|---|---|
   | `test_status_is_kept_exactly_as_sent` | `VALID` with `status=" busy "` | `status == " busy "`; `to_call_event().lifecycle_status is CallStatus.FAILED` |
   | `test_escaped_text_in_metadata_is_accepted` | `VALID` with `metadata={"note": "\\u0000"}`: six ordinary characters, not a NUL | parses; `metadata` is unchanged |

3. Append this test to `tests/integration/test_webhooks.py`:
   ```python
   async def test_nul_character_is_rejected_with_422(client: AsyncClient, engine: AsyncEngine) -> None:
       """Postgres can't store NUL, so it must fail validation (422), not the insert (503)."""
       call_id = new_id("call")
       body = payload(call_id, "ringing", 3)
       body["metadata"] = {"note": "a\u0000b"}

       response = await client.post(URL, json=body)
       assert response.status_code == 422
       assert await stored_events(engine, call_id) == 0
   ```
4. Run `uv run pytest tests/unit/test_schemas.py tests/integration/test_webhooks.py -q --tb=no`. It must report `8 failed, 24 passed`: the 7 new cases fail, and the NUL test gets 503. If it reports anything else, stop and report.
5. Make the fix in `app/schemas.py`. Add `field_validator` to the pydantic import, then add this below the imports:
   ```python
   # Postgres can't store NUL (\u0000) in text or jsonb. Rejecting it here makes it a 422,
   # a malformed payload, instead of a failed insert that returns a misleading 503.
   NO_NUL = r"^[^\x00]*$"


   def contains_nul(value: Any) -> bool:
       """True if any string inside `value` contains NUL, dict keys included."""
       if isinstance(value, str):
           return "\x00" in value
       if isinstance(value, dict):
           return any(contains_nul(k) or contains_nul(v) for k, v in value.items())
       if isinstance(value, list):
           return any(contains_nul(v) for v in value)
       return False
   ```
   In `WebhookEvent`, add `pattern=NO_NUL` to the `Field(...)` of `event_id`, `call_id` and `status`. Shorten the `status` comment to `# see domain.to_lifecycle` so the line stays within the length limit. Then add these two validators after the fields:
   ```python
   @field_validator("status")
   @classmethod
   def status_is_not_blank(cls, value: str) -> str:
       """Reject a status of only spaces. Any other status is kept exactly as sent."""
       if not value.strip():
           raise ValueError("status must not be blank")
       return value


   @field_validator("metadata")
   @classmethod
   def metadata_has_no_nul(cls, value: dict[str, Any]) -> dict[str, Any]:
       """Reject NUL anywhere in metadata, including nested keys and lists."""
       if contains_nul(value):
           raise ValueError("metadata must not contain NUL (\\u0000)")
       return value
   ```

**Verify:**
- The command from step 4 now reports `32 passed`.
- `uv run pytest` reports `51 passed`: the 41 from before, plus 10 new.
- `uv run ruff check .`, `uv run ruff format --check .` and `uv run mypy app` report no problems.

**Commit message:** `fix: reject NUL characters and blank statuses with 422`

---

## Phase 2: Read rules and the settle window

**Goal:** the rules that turn stored events into a history order, a timeline and a `settled` flag exist as pure functions with unit tests, and `SETTLE_WINDOW_SECONDS` is a setting.

**Files:** `app/domain.py`, `app/config.py`, `.env.example`, `tests/unit/test_domain.py`, `tests/unit/test_config.py`

**Steps:**
1. In `app/domain.py`, add `from collections.abc import Iterable` and change the datetime import to `from datetime import datetime, timedelta`. Append:
   ```python
   @dataclass(frozen=True, slots=True)
   class StoredEvent:
       """An event as stored in call_events, including when it reached us."""

       event_id: str
       status: str  # raw, exactly as the provider sent it
       occurred_at: datetime  # the provider's clock
       received_at: datetime  # our database's clock
       metadata: dict[str, Any]

       @property
       def lifecycle_status(self) -> CallStatus | None:
           """Our lifecycle status for this event, or None if we don't recognize it."""
           return to_lifecycle(self.status)


   @dataclass(frozen=True, slots=True)
   class CallSnapshot:
       """One call as read in a single database snapshot."""

       status: CallStatus | None  # None while the call has only unrecognized statuses
       events: list[StoredEvent]  # in history order; never empty
       read_at: datetime  # the database's clock at the time of the read

       @property
       def last_received_at(self) -> datetime:
           """When the most recent event reached us."""
           return max(event.received_at for event in self.events)


   def history_order(events: Iterable[StoredEvent]) -> list[StoredEvent]:
       """Events in the order they happened: by occurred_at, then rank, then event_id.

       Rank breaks ties between events with the same timestamp, which is common when a
       provider sends whole seconds, so initiated still comes before ringing. Unrecognized
       statuses count as rank 0.
       """

       def key(event: StoredEvent) -> tuple[datetime, int, str]:
           lifecycle = event.lifecycle_status
           rank = STATUS_RANK[lifecycle] if lifecycle is not None else 0
           return (event.occurred_at, rank, event.event_id)

       return sorted(events, key=key)


   def timeline(events: Iterable[StoredEvent]) -> dict[CallStatus, datetime | None]:
       """When the call first reached each lifecycle status, by the provider's clock.

       Every status is a key; the value is None if no event has reached it. Unrecognized
       statuses aren't part of the lifecycle, so they don't appear.
       """
       reached: dict[CallStatus, datetime | None] = dict.fromkeys(CallStatus)
       for event in events:
           status = event.lifecycle_status
           if status is None:
               continue
           earliest = reached[status]
           if earliest is None or event.occurred_at < earliest:
               reached[status] = event.occurred_at
       return reached


   def is_settled(
       status: CallStatus | None, last_received_at: datetime, now: datetime, window: timedelta
   ) -> bool:
       """True once the call is final and no new event has reached us for `window`."""
       return status is not None and is_terminal(status) and now - last_received_at >= window
   ```
2. In `app/config.py`, add `from pydantic import Field`, and this field under `database_url`:
   ```python
   # A final call is `settled` once no event has reached us for this many seconds.
   settle_window_seconds: int = Field(default=120, ge=0)
   ```
3. Append the line `SETTLE_WINDOW_SECONDS=120` to `.env.example`.
4. In `tests/unit/test_domain.py`, import `pytest`, `UTC`, `datetime` and `timedelta`, plus `StoredEvent`, `history_order`, `is_settled` and `timeline` from `app.domain`. Add these below the imports, then the tests from the first table:
   ```python
   T0 = datetime(2024, 1, 15, 10, 0, tzinfo=UTC)
   WINDOW = timedelta(seconds=120)


   def stored(event_id: str, status: str, at: int) -> StoredEvent:
       """A stored event that happened `at` seconds after T0."""
       return StoredEvent(
           event_id=event_id,
           status=status,
           occurred_at=T0 + timedelta(seconds=at),
           received_at=T0,
           metadata={},
       )
   ```
5. Write `tests/unit/test_config.py` with the tests from the second table. Construct every `Settings` as `Settings(_env_file=None)`, so a developer's local `.env` can't change the result.

| Test | Does | Expects |
|---|---|---|
| `test_history_order_uses_time_then_rank_then_event_id` | `history_order` of `stored("e5", "completed", 300)`, `("e3", "in-progress", 10)`, `("e2", "ringing", 0)`, `("e1", "initiated", 0)`, `("e4b", "hold", 10)`, `("e4a", "hold", 10)` | event IDs `["e1", "e2", "e4a", "e4b", "e3", "e5"]` |
| `test_timeline_keeps_the_earliest_time_for_each_status` | `timeline` of `("e1", "ringing", 5)`, `("e2", "ringing", 3)`, `("e3", "busy", 20)`, `("e4", "hold", 8)` | equals a dict of all five statuses: `RINGING` is `T0 + 3 s`, `FAILED` is `T0 + 20 s`, the other three are `None` |
| `test_is_settled`, parametrized as `(status, quiet_for, expected)` | `is_settled(status, last_received_at=T0, now=T0 + quiet_for, window=WINDOW)` | `final_and_window_passed`: `COMPLETED`, `WINDOW` → `True`. `final_inside_window`: `FAILED`, `WINDOW - 1 µs` → `False`. `not_final`: `IN_PROGRESS`, 1 day → `False`. `no_status`: `None`, 1 day → `False` |

| Test (`tests/unit/test_config.py`) | Does | Expects |
|---|---|---|
| `test_settle_window_defaults_to_120` | `monkeypatch.delenv("SETTLE_WINDOW_SECONDS", raising=False)` | `settle_window_seconds == 120` |
| `test_settle_window_comes_from_the_environment` | `monkeypatch.setenv("SETTLE_WINDOW_SECONDS", "5")` | `settle_window_seconds == 5` |
| `test_negative_settle_window_is_rejected` | `monkeypatch.setenv("SETTLE_WINDOW_SECONDS", "-1")` | `ValidationError` |

**Verify:**
- `uv run pytest tests/unit -v` reports `37 passed`: 14 domain, 20 schema and 3 config tests.
- `uv run pytest` reports `60 passed`.
- ruff, ruff format and mypy report no problems.

**Commit message:** `feat: add history order, timeline and settled rules`

---

## Phase 3: The read endpoints

**Goal:** both endpoints work end to end against a real Postgres, with their tests.

**Files:** `app/config.py`, `app/main.py`, `app/schemas.py`, `app/repository.py`, `app/routes/calls.py`, `tests/integration/test_calls.py`

**Steps:**
1. In `app/config.py`, import `Annotated` from `typing` and `Depends`, `Request` from `fastapi`, then append:
   ```python
   def app_settings(request: Request) -> Settings:
       """The settings this app was built with. create_app stores them on app.state."""
       # app.state is untyped; this annotation keeps mypy --strict happy.
       settings: Settings = request.app.state.settings
       return settings


   SettingsDep = Annotated[Settings, Depends(app_settings)]
   ```
2. In `app/main.py`, add `app.state.settings = cfg` right after `app = FastAPI(...)`, import `calls` from `app.routes`, and add `app.include_router(calls.router)` after the webhooks router.
3. In `app/schemas.py`, add `from datetime import datetime`, import `CallStatus` from `app.domain`, and append:
   ```python
   class CallStateResponse(BaseModel):
       call_id: str
       status: CallStatus | None  # None while the call has only unrecognized statuses
       settled: bool  # final, and no event has reached us for SETTLE_WINDOW_SECONDS
       timeline: dict[CallStatus, datetime | None]  # when the call first reached each status
       event_count: int
       last_event_received_at: datetime


   class EventResponse(BaseModel):
       event_id: str
       status: str  # exactly as the provider sent it
       lifecycle_status: CallStatus | None  # what it maps to; None if unrecognized
       occurred_at: datetime  # the provider's clock, which decides the order
       received_at: datetime  # our clock: when it reached us
       metadata: dict[str, Any]


   class CallEventsResponse(BaseModel):
       call_id: str
       events: list[EventResponse]  # in the order they happened
   ```
4. In `app/repository.py`, extend the `app.domain` import with `CallSnapshot`, `CallStatus`, `StoredEvent` and `history_order`, then append the code below. Copy the SQL exactly. asyncpg already returns `jsonb` as a `dict` and `timestamptz` as an aware UTC `datetime`, so don't add `json.loads` or timezone conversion.
   ```python
   # One statement, so the status and the history come from the same snapshot: a reader never
   # sees an event without the state change it caused, or the reverse.
   # now() is the database's clock, the same clock that set received_at.
   READ_CALL = text(
       """
       SELECT e.event_id, e.status, e.occurred_at, e.received_at, e.metadata,
              c.status AS call_status,
              now() AS read_at
       FROM call_events e
       LEFT JOIN calls c ON c.call_id = e.call_id
       WHERE e.call_id = :call_id
       """
   )


   async def read_call(engine: AsyncEngine, call_id: str) -> CallSnapshot | None:
       """The call's current status and full history, or None if no event names this call."""
       async with engine.connect() as conn:
           rows = (await conn.execute(READ_CALL, {"call_id": call_id})).all()
       if not rows:
           return None
       events = [
           StoredEvent(
               event_id=row.event_id,
               status=row.status,
               occurred_at=row.occurred_at,
               received_at=row.received_at,
               metadata=row.metadata,
           )
           for row in rows
       ]
       call_status = rows[0].call_status  # the same on every row; NULL if no calls row yet
       return CallSnapshot(
           status=CallStatus(call_status) if call_status is not None else None,
           events=history_order(events),
           read_at=rows[0].read_at,
       )
   ```
5. Create `app/routes/calls.py`:
   ```python
   from datetime import timedelta
   from typing import Annotated, Any

   from fastapi import APIRouter, HTTPException, Path
   from sqlalchemy.ext.asyncio import AsyncEngine

   from app.config import SettingsDep
   from app.db import EngineDep
   from app.domain import CallSnapshot, is_settled, timeline
   from app.repository import read_call
   from app.schemas import NO_NUL, CallEventsResponse, CallStateResponse, EventResponse

   router = APIRouter(tags=["calls"])

   # Same limits as the webhook's call_id. Postgres can't take NUL in a query either.
   CallId = Annotated[str, Path(min_length=1, max_length=255, pattern=NO_NUL)]
   NOT_FOUND: dict[int | str, dict[str, Any]] = {404: {"description": "No event names this call"}}


   async def snapshot_or_404(engine: AsyncEngine, call_id: str) -> CallSnapshot:
       snapshot = await read_call(engine, call_id)
       if snapshot is None:
           raise HTTPException(status_code=404, detail="Call not found")
       return snapshot


   @router.get("/calls/{call_id}", response_model=CallStateResponse, responses=NOT_FOUND)
   async def get_call(call_id: CallId, engine: EngineDep, settings: SettingsDep) -> CallStateResponse:
       """The call's current status, when it reached each status, and whether it has settled."""
       snapshot = await snapshot_or_404(engine, call_id)
       window = timedelta(seconds=settings.settle_window_seconds)
       return CallStateResponse(
           call_id=call_id,
           status=snapshot.status,
           settled=is_settled(snapshot.status, snapshot.last_received_at, snapshot.read_at, window),
           timeline=timeline(snapshot.events),
           event_count=len(snapshot.events),
           last_event_received_at=snapshot.last_received_at,
       )


   @router.get("/calls/{call_id}/events", response_model=CallEventsResponse, responses=NOT_FOUND)
   async def get_call_events(call_id: CallId, engine: EngineDep) -> CallEventsResponse:
       """Every stored event for the call, in the order they happened."""
       snapshot = await snapshot_or_404(engine, call_id)
       return CallEventsResponse(
           call_id=call_id,
           events=[
               EventResponse(
                   event_id=event.event_id,
                   status=event.status,
                   lifecycle_status=event.lifecycle_status,
                   occurred_at=event.occurred_at,
                   received_at=event.received_at,
                   metadata=event.metadata,
               )
               for event in snapshot.events
           ],
       )
   ```
6. Create `tests/integration/test_calls.py`. Start from the snippet below, then add the tests from the table.
   ```python
   from datetime import UTC, datetime, timedelta
   from typing import Any

   from httpx import AsyncClient

   from app.config import Settings
   from tests.helpers import app_client, new_id

   WEBHOOK = "/webhooks/call-events"
   T0 = datetime(2024, 1, 15, 10, 0, tzinfo=UTC)
   # A full call, arriving in reverse: (status, seconds after T0).
   REVERSED = [("completed", 300), ("in-progress", 10), ("ringing", 3), ("initiated", 0)]


   async def post(client: AsyncClient, call_id: str, status: str, at: int, **extra: Any) -> None:
       """Send one webhook `at` seconds after T0; `extra` overrides payload fields."""
       body = {
           "event_id": new_id("evt"),
           "call_id": call_id,
           "status": status,
           "timestamp": (T0 + timedelta(seconds=at)).isoformat(),
           "metadata": {},
       } | extra
       response = await client.post(WEBHOOK, json=body)
       assert response.status_code == 200


   def utc(at: int) -> str:
       """How the API writes T0 + `at` seconds: UTC, with a Z."""
       return (T0 + timedelta(seconds=at)).strftime("%Y-%m-%dT%H:%M:%SZ")
   ```

| Test | Does | Expects |
|---|---|---|
| `test_unknown_call_returns_404` | GET both endpoints for a new `call_id` | 404 from both |
| `test_out_of_order_call_reports_its_full_timeline` | POST `REVERSED`, then GET the call | `status == "completed"`; `timeline == {"initiated": utc(0), "ringing": utc(3), "in-progress": utc(10), "completed": utc(300), "failed": None}`; `event_count == 4` |
| `test_final_call_is_not_settled_inside_the_window` | its own client, `app_client(Settings(database_url=database_url, settle_window_seconds=3600))`; POST `completed` @300 s | `status == "completed"`; `settled is False` |
| `test_only_final_calls_settle` | its own client with `settle_window_seconds=0`; POST `completed` for one call and `in-progress` for another | `settled is True` for the first, `False` for the second |
| `test_call_with_only_unrecognized_statuses_exists` | POST `hold` @5 s, then GET both endpoints | 200; `status is None`; `settled is False`; every timeline value is `None`; `event_count == 1`; `/events` gives `[("hold", None)]` as `(status, lifecycle_status)` pairs |
| `test_history_is_in_the_order_events_happened` | POST `REVERSED`, then GET `/events` | statuses in the order `initiated, ringing, in-progress, completed`; their `received_at` values, parsed with `datetime.fromisoformat`, are in descending order |
| `test_history_keeps_the_raw_status_and_metadata` | POST `busy` @20 s with `metadata={"sip_code": 486}` | the one event has `status == "busy"`, `lifecycle_status == "failed"` and that metadata |
| `test_timestamps_are_returned_in_utc` | POST `initiated` with `timestamp="2024-01-15T15:30:00+05:30"` | `timeline["initiated"]` and the event's `occurred_at` are `"2024-01-15T10:00:00Z"`; `received_at` ends with `Z` |
| `test_nul_in_call_id_is_rejected` | GET `/calls/call%00x` and `/calls/call%00x/events` | 422 from both |
| `test_database_failure_returns_503` | `app_client(Settings(database_url="postgresql+asyncpg://x:x@127.0.0.1:1/x"))`, GET `/calls/call_x` | 503 |

The two `settled` tests build their own client with an explicit window. The shared `client` fixture reads the default, which a local `.env` could change.

**Verify:**
- With Docker running, `uv run pytest -v` reports `70 passed`: the 60 from before, plus 10 new. A second run reports the same.
- `uv run pre-commit run --all-files` shows every hook as `Passed`.

**Commit message:** `feat: add call state and event history endpoints`

---

## Phase 4: README and status

**Goal:** a reviewer can find and try the API from the README, and the doc is marked done.

**Files:** `README.md`, `docs/README.md`, this doc

**Steps:**
1. In `README.md`, add this section between `## Run` and `## Develop`:
   ````markdown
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
   ````
2. Change this doc's status to **Done**, both in its header and in [docs/README.md](README.md).

**Verify:**
- Run `docker compose up --build -d`, then the four `curl` commands from the README:
  - The POSTs return `applied`, then `stale`.
  - The call shows `"status": "completed"`, with `ringing` and `completed` times in `timeline`.
  - The events come back with `ringing` first.
  - Running the commands again returns `duplicate` for both POSTs.
  - Then run `docker compose down`.
- `uv run pytest` still reports `70 passed`.

**Commit message:** `docs: document the read API`

After this commit, **you** tag the core: `git tag v1-core`. Implementing agents don't tag.

---

## Done when

- [ ] Both read endpoints return the shapes shown under "How it works": 404 for an unknown call, `status: null` for a call with only unrecognized statuses.
- [ ] A NUL character, in the webhook or the path, and a blank status each get a 422.
- [ ] `uv run pytest` reports 70 passed.
- [ ] ruff, mypy and pre-commit report no problems.
- [ ] Git history has four new commits, one per phase, each with its own tests, made by the user after review.
- [ ] `v1-core` is tagged.

## Known gaps

- **`settled` can turn back to `false`.** If a provider retries after more than `SETTLE_WINDOW_SECONDS`, the late event restarts the window. Work triggered by `settled` should be safe to run twice.
- **Nothing announces when a call settles.** Clients have to poll. A transactional outbox (tier 4) would publish the change.
- **A `call_id` containing `/` can't be read.** The path splits on it, even when it's sent as `%2F`. Providers' call IDs don't use `/`.
- **No pagination on `/events`.** A call has a handful of events, so the full list is fine.
- **No authentication on reads.** Anyone who can reach the service can read any call.
