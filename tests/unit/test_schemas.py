from typing import Any

import pytest
from pydantic import ValidationError

from app.domain import CallStatus
from app.schemas import WebhookEvent

VALID: dict[str, Any] = {
    "event_id": "evt_abc123",
    "call_id": "call_xyz",
    "status": "completed",
    "timestamp": "2024-01-15T10:30:00Z",
    "metadata": {},
}


def test_valid_payload_is_parsed() -> None:
    """A well-formed webhook payload parses with timezone-aware timestamp."""
    event = WebhookEvent.model_validate(VALID)
    assert event.status == "completed"
    assert event.timestamp.tzinfo is not None


def test_metadata_defaults_to_empty() -> None:
    """Missing metadata defaults to an empty dictionary."""
    payload = {k: v for k, v in VALID.items() if k != "metadata"}
    event = WebhookEvent.model_validate(payload)
    assert event.metadata == {}


def test_extra_fields_are_ignored() -> None:
    """Unexpected provider fields are ignored without error."""
    event = WebhookEvent.model_validate({**VALID, "provider": "twilio"})
    assert event.event_id == "evt_abc123"


def test_unrecognized_status_is_accepted() -> None:
    """Unrecognized statuses pass payload validation for raw storage."""
    event = WebhookEvent.model_validate({**VALID, "status": "hold"})
    assert event.status == "hold"


def test_status_is_kept_exactly_as_sent() -> None:
    """Surrounding spaces on non-blank statuses are preserved verbatim."""
    event = WebhookEvent.model_validate({**VALID, "status": " busy "})
    assert event.status == " busy "
    assert event.to_call_event().lifecycle_status is CallStatus.FAILED


def test_escaped_text_in_metadata_is_accepted() -> None:
    """Literal backslash-escaped text in metadata is not a NUL character."""
    event = WebhookEvent.model_validate({**VALID, "metadata": {"note": "\\u0000"}})
    assert event.metadata == {"note": "\\u0000"}


@pytest.mark.parametrize(
    "bad_payload",
    [
        pytest.param({k: v for k, v in VALID.items() if k != "event_id"}, id="missing_event_id"),
        pytest.param({**VALID, "call_id": ""}, id="empty_call_id"),
        pytest.param({**VALID, "event_id": "e" * 256}, id="event_id_too_long"),
        pytest.param({**VALID, "status": ""}, id="empty_status"),
        pytest.param({**VALID, "timestamp": "2024-01-15T10:30:00"}, id="naive_timestamp"),
        pytest.param({**VALID, "metadata": [1, 2]}, id="non_dict_metadata"),
        pytest.param({**VALID, "status": "   "}, id="blank_status"),
        pytest.param({**VALID, "event_id": "evt\x00abc"}, id="nul_in_event_id"),
        pytest.param({**VALID, "call_id": "call\x00xyz"}, id="nul_in_call_id"),
        pytest.param({**VALID, "status": "ring\x00ing"}, id="nul_in_status"),
        pytest.param({**VALID, "metadata": {"note": "a\x00b"}}, id="nul_in_metadata_value"),
        pytest.param({**VALID, "metadata": {"sip": {"x\x00": 1}}}, id="nul_in_nested_key"),
        pytest.param({**VALID, "metadata": {"tags": ["ok", "b\x00d"]}}, id="nul_in_metadata_list"),
    ],
)
def test_invalid_payloads_are_rejected(bad_payload: dict[str, Any]) -> None:
    """Malformed payloads raise ValidationError."""
    with pytest.raises(ValidationError):
        WebhookEvent.model_validate(bad_payload)


def test_to_call_event_renames_timestamp() -> None:
    """to_call_event renames timestamp to occurred_at and preserves all fields."""
    webhook = WebhookEvent.model_validate(VALID)
    call_event = webhook.to_call_event()
    assert call_event.occurred_at == webhook.timestamp
    assert call_event.event_id == webhook.event_id
    assert call_event.call_id == webhook.call_id
    assert call_event.status == webhook.status
    assert call_event.metadata == webhook.metadata
    assert call_event.lifecycle_status is CallStatus.COMPLETED
