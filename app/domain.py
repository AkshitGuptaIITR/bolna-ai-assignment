"""Call lifecycle rules. Pure Python: no I/O, no database."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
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


@dataclass(frozen=True, slots=True)
class StoredEvent:
    """An event as stored in call_events, including when it reached us."""

    event_id: str
    status: str  # raw, exactly as the provider sent it
    occurred_at: datetime  # the provider's clock
    received_at: datetime  # our database's clock
    metadata: dict[str, Any]

    @property
    def lifecycle_status(self) -> CallStatus | None:
        """Our lifecycle status for this event, or None if we don't recognize it."""
        return to_lifecycle(self.status)


@dataclass(frozen=True, slots=True)
class CallSnapshot:
    """One call as read in a single database snapshot."""

    status: CallStatus | None  # None while the call has only unrecognized statuses
    events: list[StoredEvent]  # in history order; never empty
    read_at: datetime  # the database's clock at the time of the read

    @property
    def last_received_at(self) -> datetime:
        """When the most recent event reached us."""
        return max(event.received_at for event in self.events)


def history_order(events: Iterable[StoredEvent]) -> list[StoredEvent]:
    """Events in the order they happened: by occurred_at, then rank, then event_id.

    Rank breaks ties between events with the same timestamp, which is common when a
    provider sends whole seconds, so initiated still comes before ringing. Unrecognized
    statuses count as rank 0.
    """

    def key(event: StoredEvent) -> tuple[datetime, int, str]:
        lifecycle = event.lifecycle_status
        rank = STATUS_RANK[lifecycle] if lifecycle is not None else 0
        return (event.occurred_at, rank, event.event_id)

    return sorted(events, key=key)


def timeline(events: Iterable[StoredEvent]) -> dict[CallStatus, datetime | None]:
    """When the call first reached each lifecycle status, by the provider's clock.

    Every status is a key; the value is None if no event has reached it. Unrecognized
    statuses aren't part of the lifecycle, so they don't appear.
    """
    reached: dict[CallStatus, datetime | None] = dict.fromkeys(CallStatus)
    for event in events:
        status = event.lifecycle_status
        if status is None:
            continue
        earliest = reached[status]
        if earliest is None or event.occurred_at < earliest:
            reached[status] = event.occurred_at
    return reached


def is_settled(
    status: CallStatus | None, last_received_at: datetime, now: datetime, window: timedelta
) -> bool:
    """True once the call is final and no new event has reached us for `window`."""
    return status is not None and is_terminal(status) and now - last_received_at >= window
