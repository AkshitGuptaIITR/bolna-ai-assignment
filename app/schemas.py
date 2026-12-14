from datetime import datetime
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

from app.domain import CallEvent, CallStatus, IngestOutcome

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


class HealthResponse(BaseModel):
    """Response payload for the health check endpoint."""

    status: Literal["ok", "degraded"]
    database: Literal["ok", "unavailable"]


class WebhookEvent(BaseModel):
    """A call-status webhook, exactly as the provider sends it."""

    model_config = ConfigDict(extra="ignore")  # providers add fields; don't break on them

    event_id: str = Field(min_length=1, max_length=255, pattern=NO_NUL)
    call_id: str = Field(min_length=1, max_length=255, pattern=NO_NUL)
    status: str = Field(min_length=1, max_length=64, pattern=NO_NUL)  # see domain.to_lifecycle
    timestamp: AwareDatetime  # rejects timestamps without a timezone
    metadata: dict[str, Any] = Field(default_factory=dict)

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

    def to_call_event(self) -> CallEvent:
        """The payload's `timestamp` becomes `occurred_at` here, and nowhere else."""
        return CallEvent(
            event_id=self.event_id,
            call_id=self.call_id,
            status=self.status,
            occurred_at=self.timestamp,
            metadata=self.metadata,
        )


class IngestResponse(BaseModel):
    event_id: str
    call_id: str
    outcome: IngestOutcome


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


class ErrorDetail(BaseModel):
    """One field-level validation issue."""

    field: str
    message: str


class ErrorBody(BaseModel):
    """Consistent machine- and human-readable error payload."""

    code: str
    message: str
    details: list[ErrorDetail] = Field(default_factory=list)


class ErrorResponse(BaseModel):
    """Top-level envelope returned for all API error responses."""

    error: ErrorBody
