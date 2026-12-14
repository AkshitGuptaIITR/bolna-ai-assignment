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


@pytest.mark.parametrize(
    "bad_payload",
    [
        pytest.param({k: v for k, v in VALID.items() if k != "event_id"}, id="missing_event_id"),
        pytest.param({**VALID, "call_id": ""}, id="empty_call_id"),
        pytest.param({**VALID, "event_id": "e" * 256}, id="event_id_too_long"),
        pytest.param({**VALID, "status": ""}, id="empty_status"),
        pytest.param({**VALID, "timestamp": "2024-01-15T10:30:00"}, id="naive_timestamp"),
        pytest.param({**VALID, "metadata": [1, 2]}, id="non_dict_metadata"),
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
