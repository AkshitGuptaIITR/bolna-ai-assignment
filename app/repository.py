"""All SQL lives here (CLAUDE.md), written out in full so it can be reviewed as SQL."""

import json
import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.domain import (
    CallEvent,
    CallSnapshot,
    CallStatus,
    IngestOutcome,
    StoredEvent,
    history_order,
    lower_ranked,
    same_ranked,
)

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
