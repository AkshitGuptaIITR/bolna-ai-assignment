# Call State Service

FastAPI service that tracks telephony call state from webhook events, backed by PostgreSQL 17, async SQLAlchemy Core, and Alembic migrations.

## Prerequisites
- Docker, to run the service
- uv, only to develop and run the tests

## Run
Ports 8000 (API) and 5433 (Postgres) must be free.

```bash
docker compose up --build
```
This starts Postgres, applies the migrations and starts the API. Then open http://localhost:8000/docs for the interactive API, or http://localhost:8000/health. Stop it with `docker compose down`, or with `docker compose down -v` to delete the data too.

## API

| Endpoint | Returns |
|---|---|
| `POST /webhooks/call-events` | 200 with an `outcome`: `applied`, `stale`, `recorded` or `duplicate`. 422 for a malformed payload, 503 if the database is down |
| `GET /calls/{call_id}` | The call's `status`, when it first reached each status (`timeline`), and whether it has `settled`. 404 if no event names the call |
| `GET /calls/{call_id}/events` | Every stored event in the order it happened, with what the provider sent and when it reached us |
| `GET /health` | Whether the service and its database are up |

Every error has the same shape, for example `{"error": {"code": "not_found", "message": "Call not found", "details": []}}`. For a 422, `details` names each invalid field.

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

## How I handle duplicates

Postgres decides what counts as a duplicate, not application code. `call_events.event_id` is the primary key, and every event is inserted with `INSERT ... ON CONFLICT (event_id) DO NOTHING`. If nothing was inserted, the event is a duplicate: nothing changes, and the service returns `200 {"outcome": "duplicate"}` so the provider stops retrying.

- **There's no check-then-insert race.** If two copies arrive at the same moment, Postgres makes the second wait for the first to commit, then reports it as a duplicate. Nothing is tracked in memory, so this holds across restarts and across several instances.
- **Storing the event and updating the call happen in one transaction.** If the database fails partway through, both roll back and the service returns 503. The provider's retry is then safe.
- **A copy with the same `event_id` but a different payload** is still a duplicate. The first copy is kept and a warning is logged, since it points to a provider bug.

The tests deliver every event twice in each of the 24 possible arrival orders of a full call. A concurrency test sends all 8 deliveries of a call at once (4 events, each twice) and expects exactly 4 `duplicate` outcomes.

## How I handle ordering

Arrival order is never used. Each status has a rank: `initiated` 1, `ringing` 2, `in-progress` 3, `completed` and `failed` 4. A call's current state comes from its event with the highest **(rank, provider timestamp, `event_id`)**. Rank comes first because a call only moves forward, while timestamps from different provider systems can disagree. The timestamp only decides between events of the same rank, such as `completed` against `failed`, and `event_id` settles exact ties. Since `event_id` is unique, exactly one event wins, so any arrival order of the same events ends in the same state.

- **Postgres makes the comparison under the row lock.** Ranks live only in Python (`app/domain.py`). For each event, Python passes the statuses it outranks and the ones it ties with, and a single `INSERT ... ON CONFLICT (call_id) DO UPDATE ... WHERE` decides. Nothing is read into Python and written back, so concurrent events for one call can't overwrite each other.
- **Late events are kept.** An `in-progress` arriving after `completed` is stored with the outcome `stale` and appears in the history, which is sorted by the provider's timestamp.
- **`completed` can arrive before the rest of the history.** `GET /calls/{call_id}` reports `completed` straight away, because the call really has ended, and keeps `settled: false` until no event has arrived for `SETTLE_WINDOW_SECONDS`.

The tests check that all 24 arrival orders of a full call end as `completed` with 4 events stored, that the later final status wins a tie whichever arrives first, and that concurrent shuffled deliveries end in the same state.

## Key decisions

| Decision | Why |
|---|---|
| An append-only event log (`call_events`) plus a current-state table (`calls`) | The log keeps every event as the provider sent it and is the source of truth. `calls` is derived from the log, and it turns reading a call into a primary-key lookup |
| Store the provider's status as sent, and map known variants to the five statuses: `busy`, `no-answer` and `canceled`/`cancelled` to `failed`, `queued` to `initiated`, `answered` to `in-progress` | Nothing a provider sends is rejected or lost. An unrecognized status is stored with the outcome `recorded` and never changes a call's state |
| 200 for every delivered event, with the body naming the outcome; 422 only for malformed payloads; 503 when the database fails | Any non-2xx response makes the provider retry. A retry only helps when the failure can clear, and it's always safe because of duplicate handling |
| Timestamps must include a timezone. They're stored as `timestamptz` and returned in UTC | A timestamp without a timezone is ambiguous, so ordering by it would be a guess |
| A read gets the status and the history in one SQL statement | One statement sees one snapshot, so the status never disagrees with the history next to it |
| SQL written out in full in `app/repository.py`, with no ORM | The statements that guarantee correctness are short enough to review as SQL |
| Tests run against a real Postgres (testcontainers), never a mock or SQLite | The guarantees come from Postgres's locks and constraints, so only Postgres can prove them |

The design docs record the reasoning in full, including the alternatives rejected: [data model](docs/02-data-model.md), [ingestion](docs/03-webhook-ingestion.md), [read endpoints](docs/04-read-endpoints.md).

## Known gaps

- **No webhook signature check.** Anyone who can reach the endpoint can post events. Providers typically sign their webhooks with HMAC, and production would need to verify that first.
- **The alias list is maintained by hand.** A provider status that isn't listed is recorded but doesn't move the call. After an alias is added, events already received would need a replay into `calls`, which isn't built.
- **A resend under a new `event_id` isn't a duplicate.** The state stays correct, but the history shows the status twice.
- **`settled` is a heuristic.** A provider retry that arrives after the window turns it back to `false`. Nothing announces when a call settles, so clients have to poll.
- **Conflicting final statuses aren't flagged.** If a call receives both `completed` and `failed`, the later one wins without any alert.
- **Calls stuck in a non-final status aren't detected.**
- **Reads have no authentication or pagination,** and a `call_id` containing `/` can't be read through the URL.
- **Processing is synchronous, and there's no request size limit.** Each event takes at most two indexed statements, but a large enough burst could exceed provider timeouts. A queue would absorb it.
- **No data retention, and no load test.** `call_events` grows forever, and throughput hasn't been measured. At high volume I'd partition it by `occurred_at` and drop old partitions. Copies of an event share that value, so a primary key of `(event_id, occurred_at)` still catches them. Beyond one database, I'd shard by `call_id`, which keeps each call's duplicate checks and ordering on one node.

## One thing I'd do differently with more time

**Add a small adapter for each telephony provider in front of ingestion.** The service accepts one payload shape and one hand-written alias list. Real traffic comes from several providers, each with its own payload format, status names and signing secret. I'd add `/webhooks/{provider}/call-events`, where each provider's adapter verifies that provider's signature and maps its payload and statuses into the internal event. Duplicate handling, ordering and state would stay as they are. Because every raw event is already stored, a changed mapping could be replayed over that provider's history to rebuild `calls`.

## How AI was used

I used AI throughout, with a fixed division of work:

- **Claude, in Claude Code, as design lead.** It wrote [CLAUDE.md](CLAUDE.md), which sets the project's rules and invariants, and the design docs in [docs/](docs/README.md). Each doc records its decisions with their reasons and the alternatives rejected, then splits the work into phases, each with exact verify commands and a commit message.
- **Coding agents as implementers.** They built one phase at a time, following the rules in [docs/README.md](docs/README.md), and stopped without committing.
- **Me as reviewer and decision-maker.** I reviewed every phase and made every commit. I also challenged the designs, and some decisions came out of that. Status ranks live only in code, never in the database, so adding a status needs no data migration. A `completed` call is reported straight away but only marked `settled` after a quiet window, because downstream work shouldn't start while late events can still arrive.
- **Checks on the AI's work.** Before the ingestion and read-endpoint docs were handed over, Claude built each one on a scratch copy to confirm its code and test counts. After each implementation, it compared the code with the doc and ran the tests against a real Postgres. That's how two bugs were caught and fixed: a NUL character that returned 503 when it should have been 422, and a tie-break whose result depended on the database's locale.

Claude also drafted this README, which I reviewed. Every decision is recorded in a design doc with its reason, which is how I make sure I can justify each one.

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
