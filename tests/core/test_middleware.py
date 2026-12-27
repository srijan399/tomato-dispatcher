import json
import logging
from uuid import UUID

import pytest
from fastapi import Request
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from backend.core.config import Settings
from backend.main import create_app

pytestmark = pytest.mark.anyio
ORIGIN = "https://orders.example.com"


@pytest.fixture
async def browser(monkeypatch):
    monkeypatch.setenv("TOMATO_DB_PASSWORD", "placeholder")
    monkeypatch.setenv("TOMATO_CORS_ORIGINS", json.dumps([ORIGIN]))
    app = create_app()

    @app.get("/probe/{actor_id}")
    async def probe(actor_id: int, request: Request):
        return {"request_id": request.state.request_id}

    @app.get("/fail")
    async def fail():
        raise RuntimeError("private diagnostics")

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


async def test_log_has_safe_route_and_server_id(browser, caplog):
    caplog.set_level(logging.INFO, logger="tomato.access")
    response = await browser.get(
        "/probe/98765?token=private",
        headers={"Authorization": "Bearer private", "X-Request-ID": "private"},
    )
    assert response.status_code == 200
    request_id = response.headers["x-request-id"]
    assert UUID(request_id).version == 4
    assert response.json()["request_id"] == request_id
    records = [r for r in caplog.records if r.name == "tomato.access"]
    assert len(records) == 1
    message = records[0].getMessage()
    assert "private" not in message and "98765" not in message
    data = json.loads(message)
    assert data["request_id"] == request_id
    assert data["method"] == "GET"
    assert data["status"] == 200
    assert data["route"] == "/probe/{actor_id}"
    assert data["latency_ms"] >= 0


async def test_ids_and_cors_on_all_responses(browser):
    ids = set()
    for path, status in [
        ("/", 200),
        ("/missing", 404),
        ("/probe/x", 422),
        ("/fail", 500),
    ]:
        response = await browser.get(path, headers={"Origin": ORIGIN})
        assert response.status_code == status
        ids.add(response.headers["x-request-id"])
        assert response.headers["access-control-allow-origin"] == ORIGIN
        assert (
            "x-request-id" in response.headers["access-control-expose-headers"].lower()
        )
        exposed = response.headers["access-control-expose-headers"].lower()
        for name in (
            "ratelimit-limit",
            "ratelimit-reset",
            "ratelimit-remaining",
            "retry-after",
        ):
            assert name in exposed
        assert "access-control-allow-credentials" not in response.headers
    assert len(ids) == 4


async def test_allowed_preflight(browser):
    response = await browser.options(
        "/",
        headers={
            "Origin": ORIGIN,
            "Access-Control-Request-Method": "PATCH",
            "Access-Control-Request-Headers": (
                "authorization,content-type,idempotency-key"
            ),
        },
    )
    assert response.status_code == 200
    assert response.headers["x-request-id"]
    assert response.headers["access-control-allow-origin"] == ORIGIN
    assert "PATCH" in response.headers["access-control-allow-methods"]
    assert "Authorization" in response.headers["access-control-allow-headers"]


@pytest.mark.parametrize(
    ("origin", "method", "header"),
    [
        ("https://orders.example.com.attacker.test", "GET", "Accept"),
        (ORIGIN, "TRACE", "Accept"),
        (ORIGIN, "POST", "X-Forbidden"),
    ],
)
async def test_rejected_preflight(browser, origin, method, header):
    response = await browser.options(
        "/",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": method,
            "Access-Control-Request-Headers": header,
        },
    )
    assert response.status_code == 400
    assert response.headers["x-request-id"]
    assert response.json()["error"]["code"] == "CORS_REJECTED"
    assert response.json()["error"]["details"] == []
    if origin != ORIGIN:
        assert "access-control-allow-origin" not in response.headers


async def test_untrusted_origin_gets_no_cors_permission(browser):
    response = await browser.get("/", headers={"Origin": "https://unknown.test"})
    assert "access-control-allow-origin" not in response.headers


@pytest.mark.parametrize("origin", ["*", "https://example.org/path", "null"])
def test_bad_cors_configuration(origin):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, db_password="test", cors_origins=[origin])


async def test_500_log_is_correlated_without_private_text(browser, caplog):
    response = await browser.get("/fail?key=private")
    records = [r for r in caplog.records if r.name == "tomato.access"]
    data = json.loads(records[0].getMessage())
    assert data["request_id"] == response.headers["x-request-id"]
    assert data["status"] == 500
    assert "private" not in records[0].getMessage()


async def test_origins_empty_by_default():
    settings = Settings(db_password="placeholder", _env_file=None, cors_origins=[])
    app = create_app(settings)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/", headers={"Origin": ORIGIN})
    assert "access-control-allow-origin" not in response.headers
