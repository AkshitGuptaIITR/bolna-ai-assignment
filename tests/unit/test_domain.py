from app.domain import (
    STATUS_RANK,
    CallStatus,
    is_terminal,
    lower_ranked,
    same_ranked,
    to_lifecycle,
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
