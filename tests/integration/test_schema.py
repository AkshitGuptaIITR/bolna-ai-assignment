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
    """Duplicate event_id violates the call_events primary key."""
    first = await insert_event(engine)
    with pytest.raises(IntegrityError, match="call_events_pkey"):
        await insert_event(engine, event_id=first["event_id"])


async def test_every_call_status_is_accepted(engine: AsyncEngine) -> None:
    """Every CallStatus value is accepted by the call_status domain."""
    for status in CallStatus:
        await insert_event(engine, status=status.value)


async def test_log_accepts_any_status(engine: AsyncEngine) -> None:
    """call_events accepts provider statuses outside the five lifecycle statuses."""
    await insert_event(engine, status="busy")


async def test_calls_only_accept_lifecycle_statuses(engine: AsyncEngine) -> None:
    """calls.status still rejects statuses outside the call_status domain."""
    event = await insert_event(engine, status="busy")
    with pytest.raises(IntegrityError, match="call_status_known"):
        await insert_call(engine, event)


async def test_status_longer_than_64_is_rejected(engine: AsyncEngine) -> None:
    """A status exceeding 64 characters violates call_events_status_length."""
    with pytest.raises(IntegrityError, match="call_events_status_length"):
        await insert_event(engine, status="s" * 65)


async def test_blank_event_id_is_rejected(engine: AsyncEngine) -> None:
    """An empty event_id violates the call_events_event_id_length check constraint."""
    with pytest.raises(IntegrityError, match="call_events_event_id_length"):
        await insert_event(engine, event_id="")


async def test_metadata_must_be_a_json_object(engine: AsyncEngine) -> None:
    """Non-object JSON metadata violates call_events_metadata_is_object."""
    with pytest.raises(IntegrityError, match="call_events_metadata_is_object"):
        await insert_event(engine, metadata=json.dumps([1, 2]))


async def test_call_points_at_its_event(engine: AsyncEngine) -> None:
    """Inserting a call referencing a valid event populates default timestamps."""
    event = await insert_event(engine)
    await insert_call(engine, event)

    async with engine.connect() as conn:
        result = await conn.execute(
            text("SELECT first_seen_at, updated_at FROM calls WHERE call_id = :call_id"),
            {"call_id": event["call_id"]},
        )
        row = result.one()

    assert row.first_seen_at is not None
    assert row.updated_at is not None


async def test_call_cannot_point_at_a_missing_event(engine: AsyncEngine) -> None:
    """A call pointing at a nonexistent event violates calls_status_event_fk."""
    event = await insert_event(engine)
    with pytest.raises(IntegrityError, match="calls_status_event_fk"):
        await insert_call(engine, event, status_event_id=new_id("evt"))
