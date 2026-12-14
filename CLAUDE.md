# CLAUDE.md

This is a call-state service for the Bolna AI Product Engineer take-home. Telephony providers send call-status webhooks that can arrive **duplicated** and **out of order**. The service stores them and returns the correct current state of any call.

The goal is an exceptional submission: go deep on correctness and clarity rather than wide on features. The user must be able to defend every line in a follow-up interview.

## Stack

- **Language and framework:** Python 3.13, FastAPI, Pydantic v2
- **Database:** PostgreSQL 17, SQLAlchemy 2.0 async with the asyncpg driver, Alembic for migrations
- **Tooling:** uv, pytest with Hypothesis and testcontainers, ruff, mypy (strict)

## Commands

```bash
docker compose up --build          # API + Postgres; applies migrations on startup
docker compose up -d db            # Postgres only, for day-to-day development
uv run uvicorn app.main:app --reload  # API on the host, against that Postgres
uv sync                            # install dependencies
uv run pytest                      # all tests (Docker must be running)
uv run pytest tests/unit           # fast, no DB
uv run ruff check .
uv run ruff format --check .
uv run mypy app
uv run pre-commit run --all-files  # ruff + mypy, same as the git hook
uv run alembic revision -m "msg"   # new migration
uv run python scripts/simulate.py  # sends shuffled + duplicated events to a running API
```

The dev machine runs Windows, and reviewers probably use macOS or Linux. Everything must run through `docker compose` and `uv` alone, with no OS-specific scripts. A Makefile can wrap these commands, but it must never be the only way to run them.

## Layout

```
app/
  main.py            app factory, lifespan (engine), router wiring
  config.py          settings from env (pydantic-settings)
  db.py              engine creation + FastAPI dependency
  domain.py          CallStatus, STATUS_RANK, ordering rules: pure, no I/O
  schemas.py         Pydantic request/response models
  repository.py      ALL SQL lives here
  routes/            webhooks.py, calls.py, health.py
migrations/          Alembic
tests/unit/          domain logic, no DB
tests/integration/   API + real Postgres
scripts/             simulate.py, load tests
docs/README.md       design-doc index + rules for implementing agents
docs/NN-*.md         design docs, implemented phase by phase
docs/adr/            one short ADR per significant decision
```

Implementation is driven by the design docs in `docs/`. Claude writes them; implementing agents build one phase at a time, following the rules in `docs/README.md`.

## API

- `POST /webhooks/call-events` ingests an event and returns `200 {"outcome": "applied" | "stale" | "recorded" | "duplicate"}`.
- `GET /calls/{call_id}` returns the call's current state and when it reached each status. A call known only through unrecognized statuses returns 200 with `status: null` and its history, not a 404. `settled` becomes true once the call is final and no event has arrived for `SETTLE_WINDOW_SECONDS` (an environment variable, default 120).
- `GET /calls/{call_id}/events` returns the call's full event history.
- `GET /health` reports whether the service is up.

## Core invariants (do not break)

1. **Postgres rejects duplicates, not Python.** `call_events.event_id` is the primary key, and inserts use `ON CONFLICT DO NOTHING`. Never check before inserting, and never track seen events in memory.
2. **The current state comes from the event with the highest `(status rank, occurred_at, event_id)`.** `occurred_at` is the provider's `timestamp`, never our arrival time. Ranks are initiated 1, ringing 2, in-progress 3, completed/failed 4 (final). They live only in `app/domain.py` and are **never stored in the database**. `call_events.status` is the provider's raw status. `calls.status` is always one of the five, mapped by `to_lifecycle()` and `STATUS_ALIASES` in `app/domain.py`. Never use arrival order, and never use timestamps alone. Any ordering of the same set of events must produce the same final state.
3. **Each event is processed in one transaction.** First insert the event into `call_events`. Then make a single conditional upsert into `calls` (`ON CONFLICT (call_id) DO UPDATE ... WHERE`). The incoming event replaces the current state if the current status is one it outranks, or one it ties with while being later. Python passes both status lists from `app/domain.py`, so Postgres makes the comparison under the row lock. Don't read the state into Python, change it and write it back, and don't add locks in application code.
4. **Every non-duplicate event is stored, including stale ones and ones with unrecognized statuses.** An unrecognized status never changes a call's state. `calls` is derived data and must be rebuildable from `call_events`.
5. **Response codes:**
   - 200 for applied, stale, recorded and duplicate events, with the body saying which
   - 422 for malformed payloads only. An unrecognized status is not malformed
   - 5xx when the database or other infrastructure fails, so the provider retries (safe because of rule 1)
6. **Timestamps must include a timezone.** Store them as `TIMESTAMPTZ`, return them in UTC, and reject timestamps that have no timezone.

Changing any of these needs an ADR in `docs/adr/` and the user's explicit agreement.

## Code conventions

- Keep the two critical SQL statements explicit and readable in `repository.py`. Don't hide them behind ORM abstractions.
- Business rules go in `domain.py` as pure functions with unit tests.
- Use type hints everywhere; `mypy --strict` must pass on `app/`.
- Every webhook writes a structured log entry with `event_id`, `call_id`, `status` and `outcome`.
- Configuration comes from environment variables, with `.env.example` as the template. Never read, edit or commit `.env`.
- Prefer obvious code over clever code. When you choose between approaches, record the alternative and the reason in an ADR or a short comment.
- Don't add a dependency or infrastructure (Kafka, Redis, Celery…) without a stated reason and the user's OK.

## Testing

- Test database behaviour against real Postgres through testcontainers. Never use SQLite or a mocked database.
- Required test suites:
  - duplicate delivery
  - out-of-order delivery
  - same final state for every ordering of the same events, including orderings generated with Hypothesis
  - concurrent ingestion of events for the same call
- New behaviour ships with its test in the same commit. A bug fix starts with a failing test.
- "Done" means `ruff`, `mypy` and `pytest` all pass. Report the passed, failed and skipped counts, not just "tests pass".

## Scope and order of work

Finish each tier before starting the next:

1. **Core:** the ingest, current-state and history endpoints, the invariants above, and the duplicate and ordering tests. Tag this point `v1-core` so reviewers can see what fits the 4-hour brief.
2. **Proof:** property-based and concurrency tests, plus GitHub Actions CI.
3. **Operability:** structured logging, health and readiness checks, metrics broken down by outcome, and the simulator script.
4. **Product depth:**
   - flag calls that receive conflicting final statuses
   - detect calls stuck in a non-final status
   - add a transactional outbox for state-change notifications
   - verify webhook signatures with HMAC
5. **Docs:**
   - a README with setup, the brief's three questions answered under their own headings, decisions, known gaps, and how AI was used
   - ADRs
   - a sequence diagram

## Git

- The commit history is a deliverable. Make small commits with one logical change each, using Conventional Commits (`feat:`, `fix:`, `test:`, `docs:`, `refactor:`, `chore:`).
- Never squash, rewrite pushed history, or commit secrets.
- Implementing agents don't commit. At the end of each design-doc phase, they stop and report. The user reviews the work and commits it with the message the phase gives.
- When behaviour changes, update the README's decisions and known-gaps sections in the same commit.
