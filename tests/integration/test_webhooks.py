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


async def test_first_event_creates_the_call(client: AsyncClient, engine: AsyncEngine) -> None:
    """The first recognized event creates the call row with outcome applied."""
    call_id = new_id("call")
    response = await client.post(URL, json=payload(call_id, "initiated", 0))
    assert response.status_code == 200
    assert response.json()["outcome"] == "applied"
    assert await current_status(engine, call_id) == "initiated"


async def test_duplicate_is_acknowledged_and_stored_once(
    client: AsyncClient, engine: AsyncEngine
) -> None:
    """Delivering the same event twice yields applied then duplicate, storing one row."""
    call_id = new_id("call")
    body = payload(call_id, "ringing", 3)

    first = await client.post(URL, json=body)
    second = await client.post(URL, json=body)

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json()["outcome"] == "applied"
    assert second.json()["outcome"] == "duplicate"
    assert await stored_events(engine, call_id) == 1


async def test_duplicate_with_different_payload_logs_a_warning(
    client: AsyncClient, engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    """A duplicate event_id with a different payload keeps the first copy and logs a warning."""
    call_id = new_id("call")
    eid = new_id("evt")

    first = await client.post(URL, json=payload(call_id, "ringing", 3, event_id=eid))
    assert first.status_code == 200
    assert first.json()["outcome"] == "applied"

    with caplog.at_level(logging.WARNING):
        second = await client.post(URL, json=payload(call_id, "in-progress", 10, event_id=eid))

    assert second.status_code == 200
    assert second.json()["outcome"] == "duplicate"
    assert any(
        r.levelno == logging.WARNING and getattr(r, "event_id", None) == eid for r in caplog.records
    )
    assert await current_status(engine, call_id) == "ringing"


async def test_late_event_after_final_status_is_stale(
    client: AsyncClient, engine: AsyncEngine
) -> None:
    """An earlier-ranked event arriving after a final status is stored as stale."""
    call_id = new_id("call")

    first = await client.post(URL, json=payload(call_id, "completed", 300))
    second = await client.post(URL, json=payload(call_id, "in-progress", 10))

    assert first.json()["outcome"] == "applied"
    assert second.json()["outcome"] == "stale"
    assert await current_status(engine, call_id) == "completed"
    assert await stored_events(engine, call_id) == 2


async def test_later_final_status_wins_a_tie(client: AsyncClient, engine: AsyncEngine) -> None:
    """When two final statuses tie in rank, the later occurred_at wins regardless of arrival."""
    pair = [("failed", 200), ("completed", 300)]
    for order in (pair, list(reversed(pair))):
        call_id = new_id("call")
        for status, at in order:
            response = await client.post(URL, json=payload(call_id, status, at))
            assert response.status_code == 200
        assert await current_status(engine, call_id) == "completed"


async def test_busy_ends_the_call_as_failed(client: AsyncClient, engine: AsyncEngine) -> None:
    """Provider alias busy sets calls.status to failed while storing raw 'busy' in call_events."""
    call_id = new_id("call")
    busy_eid = new_id("evt")

    first = await client.post(URL, json=payload(call_id, "ringing", 3))
    second = await client.post(URL, json=payload(call_id, "busy", 20, event_id=busy_eid))

    assert first.json()["outcome"] == "applied"
    assert second.json()["outcome"] == "applied"
    assert await current_status(engine, call_id) == "failed"

    async with engine.connect() as conn:
        result = await conn.execute(
            text("SELECT status FROM call_events WHERE event_id = :eid"), {"eid": busy_eid}
        )
        assert result.scalar_one() == "busy"


async def test_unrecognized_status_is_recorded_without_changing_state(
    client: AsyncClient, engine: AsyncEngine
) -> None:
    """An unrecognized status is stored in call_events without creating or updating calls."""
    call_id = new_id("call")

    first = await client.post(URL, json=payload(call_id, "hold", 5))
    assert first.status_code == 200
    assert first.json()["outcome"] == "recorded"
    assert await current_status(engine, call_id) is None

    second = await client.post(URL, json=payload(call_id, "ringing", 3))
    assert second.status_code == 200
    assert second.json()["outcome"] == "applied"
    assert await current_status(engine, call_id) == "ringing"
    assert await stored_events(engine, call_id) == 2


async def test_malformed_payload_is_rejected_and_not_stored(
    client: AsyncClient, engine: AsyncEngine
) -> None:
    """A payload missing a required field returns 422 and stores nothing."""
    call_id = new_id("call")
    bad = payload(call_id, "initiated", 0)
    bad.pop("timestamp")

    response = await client.post(URL, json=bad)
    assert response.status_code == 422
    assert response.json() == {
        "error": {
            "code": "validation_error",
            "message": "Request validation failed.",
            "details": [{"field": "timestamp", "message": "Field required"}],
        }
    }
    assert await stored_events(engine, call_id) == 0


async def test_database_failure_returns_503() -> None:
    """Infrastructure failure returns 503 so the provider retries safely."""
    settings = Settings(database_url="postgresql+asyncpg://x:x@127.0.0.1:1/x")
    async with app_client(settings) as client:
        response = await client.post(URL, json=payload(new_id("call"), "initiated", 0))
    assert response.status_code == 503
    assert response.json() == {
        "error": {
            "code": "database_unavailable",
            "message": "Database unavailable; retry later.",
            "details": [],
        }
    }


async def test_nul_character_is_rejected_with_422(client: AsyncClient, engine: AsyncEngine) -> None:
    """Postgres can't store NUL, so it must fail validation (422), not the insert (503)."""
    call_id = new_id("call")
    body = payload(call_id, "ringing", 3)
    body["metadata"] = {"note": "a\u0000b"}

    response = await client.post(URL, json=body)
    assert response.status_code == 422
    assert response.json() == {
        "error": {
            "code": "validation_error",
            "message": "Request validation failed.",
            "details": [
                {"field": "metadata", "message": "metadata must not contain NUL (\\u0000)"}
            ],
        }
    }
    assert await stored_events(engine, call_id) == 0
