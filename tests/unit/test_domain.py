from datetime import UTC, datetime, timedelta

import pytest

from app.domain import (
    STATUS_RANK,
    CallStatus,
    StoredEvent,
    history_order,
    is_settled,
    is_terminal,
    lower_ranked,
    same_ranked,
    timeline,
    to_lifecycle,
)

T0 = datetime(2024, 1, 15, 10, 0, tzinfo=UTC)
WINDOW = timedelta(seconds=120)


def stored(event_id: str, status: str, at: int) -> StoredEvent:
    """A stored event that happened `at` seconds after T0."""
    return StoredEvent(
        event_id=event_id,
        status=status,
        occurred_at=T0 + timedelta(seconds=at),
        received_at=T0,
        metadata={},
    )


def test_every_status_has_a_rank() -> None:
    """Every CallStatus member has an entry in STATUS_RANK."""
    assert set(STATUS_RANK) == set(CallStatus)


def test_ranks_follow_the_lifecycle() -> None:
    """Ranks strictly increase along the lifecycle, with terminal statuses tied."""
    assert (
        STATUS_RANK[CallStatus.INITIATED]
        < STATUS_RANK[CallStatus.RINGING]
        < STATUS_RANK[CallStatus.IN_PROGRESS]
        < STATUS_RANK[CallStatus.COMPLETED]
    )
    assert STATUS_RANK[CallStatus.COMPLETED] == STATUS_RANK[CallStatus.FAILED]


def test_only_completed_and_failed_are_terminal() -> None:
    """Only COMPLETED and FAILED are terminal statuses."""
    terminal = {s for s in CallStatus if is_terminal(s)}
    assert terminal == {CallStatus.COMPLETED, CallStatus.FAILED}


def test_lower_ranked_lists_earlier_statuses() -> None:
    """lower_ranked returns all statuses strictly earlier in the lifecycle."""
    assert lower_ranked(CallStatus.IN_PROGRESS) == [
        CallStatus.INITIATED,
        CallStatus.RINGING,
    ]
    assert lower_ranked(CallStatus.INITIATED) == []


def test_final_statuses_tie_with_each_other() -> None:
    """Terminal statuses tie with each other; non-terminal statuses tie only with themselves."""
    assert (
        same_ranked(CallStatus.COMPLETED)
        == same_ranked(CallStatus.FAILED)
        == [CallStatus.COMPLETED, CallStatus.FAILED]
    )
    assert same_ranked(CallStatus.RINGING) == [CallStatus.RINGING]


def test_lifecycle_statuses_map_to_themselves() -> None:
    """Every CallStatus value maps to itself regardless of case, underscores, or spaces."""
    for status in CallStatus:
        assert to_lifecycle(status.value) is status
    assert to_lifecycle("Completed") is CallStatus.COMPLETED
    assert to_lifecycle("IN_PROGRESS") is CallStatus.IN_PROGRESS
    assert to_lifecycle("in progress") is CallStatus.IN_PROGRESS


def test_provider_aliases_map_to_lifecycle_statuses() -> None:
    """Known provider aliases normalize and map to their corresponding CallStatus."""
    assert to_lifecycle("queued") is CallStatus.INITIATED
    assert to_lifecycle("Queued") is CallStatus.INITIATED
    assert to_lifecycle("answered") is CallStatus.IN_PROGRESS
    for raw in ("busy", "no-answer", "No_Answer", "canceled", "cancelled"):
        assert to_lifecycle(raw) is CallStatus.FAILED


def test_unrecognized_status_maps_to_none() -> None:
    """Unrecognized or blank statuses return None instead of raising."""
    assert to_lifecycle("hold") is None
    assert to_lifecycle("   ") is None


def test_history_order_uses_time_then_rank_then_event_id() -> None:
    """Events sort by occurred_at, then rank (0 for unrecognized), then event_id."""
    events = [
        stored("e5", "completed", 300),
        stored("e3", "in-progress", 10),
        stored("e2", "ringing", 0),
        stored("e1", "initiated", 0),
        stored("e4b", "hold", 10),
        stored("e4a", "hold", 10),
    ]
    ordered = history_order(events)
    assert [e.event_id for e in ordered] == ["e1", "e2", "e4a", "e4b", "e3", "e5"]


def test_timeline_keeps_the_earliest_time_for_each_status() -> None:
    """Timeline maps all five lifecycle statuses to their earliest occurred_at or None."""
    events = [
        stored("e1", "ringing", 5),
        stored("e2", "ringing", 3),
        stored("e3", "busy", 20),
        stored("e4", "hold", 8),
    ]
    assert timeline(events) == {
        CallStatus.INITIATED: None,
        CallStatus.RINGING: T0 + timedelta(seconds=3),
        CallStatus.IN_PROGRESS: None,
        CallStatus.COMPLETED: None,
        CallStatus.FAILED: T0 + timedelta(seconds=20),
    }


@pytest.mark.parametrize(
    ("status", "quiet_for", "expected"),
    [
        pytest.param(CallStatus.COMPLETED, WINDOW, True, id="final_and_window_passed"),
        pytest.param(
            CallStatus.FAILED,
            WINDOW - timedelta(microseconds=1),
            False,
            id="final_inside_window",
        ),
        pytest.param(CallStatus.IN_PROGRESS, timedelta(days=1), False, id="not_final"),
        pytest.param(None, timedelta(days=1), False, id="no_status"),
    ],
)
def test_is_settled(status: CallStatus | None, quiet_for: timedelta, expected: bool) -> None:
    """Only terminal calls whose quiet window has elapsed are settled."""
    assert is_settled(status, last_received_at=T0, now=T0 + quiet_for, window=WINDOW) is expected
