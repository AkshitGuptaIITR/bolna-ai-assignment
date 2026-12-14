from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.domain import CallEvent, IngestOutcome


class HealthResponse(BaseModel):
    """Response payload for the health check endpoint."""

    status: Literal["ok", "degraded"]
    database: Literal["ok", "unavailable"]


class WebhookEvent(BaseModel):
    """A call-status webhook, exactly as the provider sends it."""

    model_config = ConfigDict(extra="ignore")  # providers add fields; don't break on them

    event_id: str = Field(min_length=1, max_length=255)
    call_id: str = Field(min_length=1, max_length=255)
    status: str = Field(min_length=1, max_length=64)  # any value; see domain.to_lifecycle
    timestamp: AwareDatetime  # rejects timestamps without a timezone
    metadata: dict[str, Any] = Field(default_factory=dict)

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
