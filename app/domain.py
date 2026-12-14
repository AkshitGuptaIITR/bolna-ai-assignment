"""Call lifecycle rules. Pure Python: no I/O, no database."""

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any, Final


class CallStatus(StrEnum):
    INITIATED = "initiated"
    RINGING = "ringing"
    IN_PROGRESS = "in-progress"
    COMPLETED = "completed"
    FAILED = "failed"


TERMINAL_RANK: Final = 4

# A higher rank means further along the lifecycle. Completed and failed share the top rank
# because both are final. A tie goes to the later occurred_at, then the larger event_id
# (CLAUDE.md, invariant 2).
STATUS_RANK: Final[dict[CallStatus, int]] = {
    CallStatus.INITIATED: 1,
    CallStatus.RINGING: 2,
    CallStatus.IN_PROGRESS: 3,
    CallStatus.COMPLETED: TERMINAL_RANK,
    CallStatus.FAILED: TERMINAL_RANK,
}


def is_terminal(status: CallStatus) -> bool:
    """True if no later event can move the call past this status."""
    return STATUS_RANK[status] == TERMINAL_RANK


# The two lists below let Postgres compare events without storing any rank (see "Schema").
def lower_ranked(status: CallStatus) -> list[CallStatus]:
    """Statuses that an event with this status replaces outright: earlier in the lifecycle."""
    return [s for s in CallStatus if STATUS_RANK[s] < STATUS_RANK[status]]


def same_ranked(status: CallStatus) -> list[CallStatus]:
    """Statuses this status ties with, itself included. A tie goes to the later event."""
    return [s for s in CallStatus if STATUS_RANK[s] == STATUS_RANK[status]]


# Provider statuses that mean one of our five. Keys are normalized (see to_lifecycle).
STATUS_ALIASES: Final[dict[str, CallStatus]] = {
    "queued": CallStatus.INITIATED,
    "answered": CallStatus.IN_PROGRESS,
    "busy": CallStatus.FAILED,
    "no-answer": CallStatus.FAILED,
    "canceled": CallStatus.FAILED,
    "cancelled": CallStatus.FAILED,
}


def to_lifecycle(raw_status: str) -> CallStatus | None:
    """Map a provider's status to one of our five, or None if we don't recognize it.

    Matching ignores case, surrounding spaces, and the difference between "-", "_" and " ".
    """
    key = raw_status.strip().lower().replace("_", "-").replace(" ", "-")
    if key in STATUS_ALIASES:
        return STATUS_ALIASES[key]
    try:
        return CallStatus(key)
    except ValueError:
        return None


class IngestOutcome(StrEnum):
    APPLIED = "applied"  # stored, and now the call's current state
    STALE = "stale"  # stored, but the call was already further along
    RECORDED = "recorded"  # stored in the history; status not recognized, state unchanged
    DUPLICATE = "duplicate"  # already stored; nothing changed


@dataclass(frozen=True, slots=True)
class CallEvent:
    """One status event. `status` is exactly what the provider sent."""

    event_id: str
    call_id: str
    status: str
    occurred_at: datetime
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def lifecycle_status(self) -> CallStatus | None:
        """Our lifecycle status for this event, or None if we don't recognize it."""
        return to_lifecycle(self.status)
