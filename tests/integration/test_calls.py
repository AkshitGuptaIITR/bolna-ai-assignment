from datetime import UTC, datetime, timedelta
from typing import Any

from httpx import AsyncClient

from app.config import Settings
from tests.helpers import app_client, new_id

WEBHOOK = "/webhooks/call-events"
T0 = datetime(2024, 1, 15, 10, 0, tzinfo=UTC)
# A full call, arriving in reverse: (status, seconds after T0).
REVERSED = [("completed", 300), ("in-progress", 10), ("ringing", 3), ("initiated", 0)]


async def post(client: AsyncClient, call_id: str, status: str, at: int, **extra: Any) -> None:
    """Send one webhook `at` seconds after T0; `extra` overrides payload fields."""
    body = {
        "event_id": new_id("evt"),
        "call_id": call_id,
        "status": status,
        "timestamp": (T0 + timedelta(seconds=at)).isoformat(),
        "metadata": {},
    } | extra
    response = await client.post(WEBHOOK, json=body)
    assert response.status_code == 200


def utc(at: int) -> str:
    """How the API writes T0 + `at` seconds: UTC, with a Z."""
    return (T0 + timedelta(seconds=at)).strftime("%Y-%m-%dT%H:%M:%SZ")


async def test_unknown_call_returns_404(client: AsyncClient) -> None:
    """Both read endpoints return 404 when no event names the call."""
    call_id = new_id("call")
    state_resp = await client.get(f"/calls/{call_id}")
    events_resp = await client.get(f"/calls/{call_id}/events")
    expected = {"error": {"code": "not_found", "message": "Call not found", "details": []}}
    assert state_resp.status_code == 404
    assert state_resp.json() == expected
    assert events_resp.status_code == 404
    assert events_resp.json() == expected


async def test_out_of_order_call_reports_its_full_timeline(client: AsyncClient) -> None:
    """Out-of-order events still yield the final status and complete timeline."""
    call_id = new_id("call")
    for status, at in REVERSED:
        await post(client, call_id, status, at)

    response = await client.get(f"/calls/{call_id}")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "completed"
    assert data["timeline"] == {
        "initiated": utc(0),
        "ringing": utc(3),
        "in-progress": utc(10),
        "completed": utc(300),
        "failed": None,
    }
    assert data["event_count"] == 4


async def test_final_call_is_not_settled_inside_the_window(database_url: str) -> None:
    """A final call is not settled until settle_window_seconds has elapsed."""
    call_id = new_id("call")
    settings = Settings(database_url=database_url, settle_window_seconds=3600)
    async with app_client(settings) as client:
        await post(client, call_id, "completed", 300)
        response = await client.get(f"/calls/{call_id}")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "completed"
    assert data["settled"] is False


async def test_only_final_calls_settle(database_url: str) -> None:
    """Even with a zero-second window, only terminal statuses become settled."""
    final_id = new_id("call")
    active_id = new_id("call")
    settings = Settings(database_url=database_url, settle_window_seconds=0)
    async with app_client(settings) as client:
        await post(client, final_id, "completed", 300)
        await post(client, active_id, "in-progress", 10)
        final_resp = await client.get(f"/calls/{final_id}")
        active_resp = await client.get(f"/calls/{active_id}")
    assert final_resp.json()["settled"] is True
    assert active_resp.json()["settled"] is False


async def test_call_with_only_unrecognized_statuses_exists(client: AsyncClient) -> None:
    """A call seen only with unrecognized statuses returns 200 with status null."""
    call_id = new_id("call")
    await post(client, call_id, "hold", 5)

    state_resp = await client.get(f"/calls/{call_id}")
    events_resp = await client.get(f"/calls/{call_id}/events")

    assert state_resp.status_code == 200
    state = state_resp.json()
    assert state["status"] is None
    assert state["settled"] is False
    assert all(value is None for value in state["timeline"].values())
    assert state["event_count"] == 1

    assert events_resp.status_code == 200
    events = events_resp.json()["events"]
    assert [(e["status"], e["lifecycle_status"]) for e in events] == [("hold", None)]


async def test_history_is_in_the_order_events_happened(client: AsyncClient) -> None:
    """Events are ordered by occurred_at while preserving arrival order in received_at."""
    call_id = new_id("call")
    for status, at in REVERSED:
        await post(client, call_id, status, at)

    response = await client.get(f"/calls/{call_id}/events")
    assert response.status_code == 200
    events = response.json()["events"]
    assert [e["status"] for e in events] == ["initiated", "ringing", "in-progress", "completed"]
    received = [datetime.fromisoformat(e["received_at"]) for e in events]
    assert received == sorted(received, reverse=True)


async def test_history_keeps_the_raw_status_and_metadata(client: AsyncClient) -> None:
    """Event history preserves the provider's raw status alongside mapped lifecycle_status."""
    call_id = new_id("call")
    await post(client, call_id, "busy", 20, metadata={"sip_code": 486})

    response = await client.get(f"/calls/{call_id}/events")
    assert response.status_code == 200
    events = response.json()["events"]
    assert len(events) == 1
    assert events[0]["status"] == "busy"
    assert events[0]["lifecycle_status"] == "failed"
    assert events[0]["metadata"] == {"sip_code": 486}


async def test_timestamps_are_returned_in_utc(client: AsyncClient) -> None:
    """Input offsets normalize to UTC and API timestamps end with Z."""
    call_id = new_id("call")
    await post(client, call_id, "initiated", 0, timestamp="2024-01-15T15:30:00+05:30")

    state_resp = await client.get(f"/calls/{call_id}")
    events_resp = await client.get(f"/calls/{call_id}/events")

    assert state_resp.json()["timeline"]["initiated"] == "2024-01-15T10:00:00Z"
    event = events_resp.json()["events"][0]
    assert event["occurred_at"] == "2024-01-15T10:00:00Z"
    assert event["received_at"].endswith("Z")


async def test_nul_in_call_id_is_rejected(client: AsyncClient) -> None:
    """A NUL byte in the call_id path parameter returns 422 on both endpoints."""
    state_resp = await client.get("/calls/call%00x")
    events_resp = await client.get("/calls/call%00x/events")
    assert state_resp.status_code == 422
    assert state_resp.json()["error"]["code"] == "validation_error"
    assert state_resp.json()["error"]["details"][0]["field"] == "call_id"
    assert events_resp.status_code == 422
    assert events_resp.json()["error"]["code"] == "validation_error"
    assert events_resp.json()["error"]["details"][0]["field"] == "call_id"


async def test_database_failure_returns_503() -> None:
    """Database failure on read returns 503."""
    settings = Settings(database_url="postgresql+asyncpg://x:x@127.0.0.1:1/x")
    async with app_client(settings) as client:
        response = await client.get("/calls/call_x")
    assert response.status_code == 503
    assert response.json() == {
        "error": {
            "code": "database_unavailable",
            "message": "Database unavailable; retry later.",
            "details": [],
        }
    }
