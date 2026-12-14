from datetime import timedelta
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Path
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config import SettingsDep
from app.db import EngineDep
from app.domain import CallSnapshot, is_settled, timeline
from app.repository import read_call
from app.schemas import NO_NUL, CallEventsResponse, CallStateResponse, ErrorResponse, EventResponse

router = APIRouter(
    tags=["calls"],
    responses={503: {"model": ErrorResponse, "description": "Database unavailable"}},
)

# Same limits as the webhook's call_id. Postgres can't take NUL in a query either.
CallId = Annotated[str, Path(min_length=1, max_length=255, pattern=NO_NUL)]
NOT_FOUND: dict[int | str, dict[str, Any]] = {
    404: {"description": "No event names this call", "model": ErrorResponse}
}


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
