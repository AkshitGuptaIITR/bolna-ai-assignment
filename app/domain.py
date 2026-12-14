"""Call lifecycle rules. Pure Python: no I/O, no database."""

from enum import StrEnum
from typing import Final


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
