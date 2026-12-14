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
