from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient

from app.errors import register_exception_handlers
from app.schemas import WebhookEvent


def build_test_app() -> FastAPI:
    app = FastAPI()
    register_exception_handlers(app)

    @app.post("/events")
    async def create_event(payload: WebhookEvent) -> dict[str, str]:
        return {"event_id": payload.event_id}

    @app.get("/items/{item_id}")
    async def get_item(item_id: int) -> dict[str, int]:
        return {"item_id": item_id}

    @app.get("/http-error")
    async def raise_http_error() -> None:
        raise HTTPException(status_code=404, detail="Item not found")

    @app.get("/boom")
    async def raise_unexpected() -> None:
        raise RuntimeError("sensitive internal details")

    return app


async def test_missing_field_returns_formatted_validation_error() -> None:
    app = build_test_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/events",
            json={"event_id": "eve-1", "call_id": "call-1", "status": "ringing"},
        )

    assert response.status_code == 422
    body = response.json()
    assert body == {
        "error": {
            "code": "validation_error",
            "message": "Request validation failed.",
            "details": [{"field": "timestamp", "message": "Field required"}],
        }
    }
    assert "input" not in str(body)
    assert "loc" not in str(body)


async def test_validator_error_strips_value_error_prefix() -> None:
    app = build_test_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/events",
            json={
                "event_id": "eve-1",
                "call_id": "call-1",
                "status": "   ",
                "timestamp": "2024-01-15T10:30:00Z",
            },
        )

    assert response.status_code == 422
    assert response.json() == {
        "error": {
            "code": "validation_error",
            "message": "Request validation failed.",
            "details": [{"field": "status", "message": "status must not be blank"}],
        }
    }


async def test_invalid_json_returns_body_validation_error() -> None:
    app = build_test_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/events",
            content=b"{not-valid-json",
            headers={"content-type": "application/json"},
        )

    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "validation_error"
    assert body["error"]["details"][0]["field"] == "body"


async def test_path_parameter_validation_error_strips_path_prefix() -> None:
    app = build_test_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/items/not-an-int")

    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "validation_error"
    assert body["error"]["details"][0]["field"] == "item_id"


async def test_http_exception_and_router_errors_use_unified_envelope() -> None:
    app = build_test_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        explicit_404 = await client.get("/http-error")
        unknown_route = await client.get("/does-not-exist")
        wrong_method = await client.get("/events")

    assert explicit_404.status_code == 404
    assert explicit_404.json() == {
        "error": {"code": "not_found", "message": "Item not found", "details": []}
    }

    assert unknown_route.status_code == 404
    assert unknown_route.json() == {
        "error": {"code": "not_found", "message": "Not Found", "details": []}
    }

    assert wrong_method.status_code == 405
    assert wrong_method.json() == {
        "error": {"code": "method_not_allowed", "message": "Method Not Allowed", "details": []}
    }
    assert "POST" in wrong_method.headers["allow"]


async def test_unhandled_exception_returns_safe_500_envelope() -> None:
    app = build_test_app()
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/boom")

    assert response.status_code == 500
    assert response.json() == {
        "error": {
            "code": "internal_error",
            "message": "An unexpected error occurred.",
            "details": [],
        }
    }
