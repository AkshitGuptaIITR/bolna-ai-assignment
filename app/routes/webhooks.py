import logging

from fastapi import APIRouter

from app.db import EngineDep
from app.repository import ingest_event
from app.schemas import ErrorResponse, IngestResponse, WebhookEvent

logger = logging.getLogger(__name__)

router = APIRouter(
    tags=["webhooks"],
    responses={503: {"model": ErrorResponse, "description": "Database unavailable"}},
)


@router.post("/webhooks/call-events", response_model=IngestResponse)
async def receive_call_event(payload: WebhookEvent, engine: EngineDep) -> IngestResponse:
    """Ingest one call-status webhook idempotently and in any order."""
    outcome = await ingest_event(engine, payload.to_call_event())
    logger.info(
        "Webhook processed",
        extra={
            "event_id": payload.event_id,
            "call_id": payload.call_id,
            "status": payload.status,
            "outcome": outcome.value,
        },
    )
    return IngestResponse(
        event_id=payload.event_id,
        call_id=payload.call_id,
        outcome=outcome,
    )
