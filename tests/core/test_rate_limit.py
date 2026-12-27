import asyncio

import pytest
from pydantic import SecretStr

from backend.core import rate_limit

pytestmark = pytest.mark.anyio
ME = "/api/actors/me"


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch):
    monkeypatch.setattr(rate_limit, "monotonic", lambda: 115.5)


async def test_concurrent_cutoff_and_reset(client, auth, monkeypatch):
    monkeypatch.setitem(rate_limit.LIMITS, "actor", 3)
    headers = auth()
    results = await asyncio.gather(*(client.get(ME, headers=headers) for _ in range(8)))
    allowed = [r for r in results if r.status_code == 200]
    assert sorted(r.headers["RateLimit-Remaining"] for r in allowed) == ["0", "1", "2"]
    for r in results:
        assert r.headers["RateLimit-Limit"] == "3"
        assert r.headers["RateLimit-Reset"] == "5"
        if r.status_code != 200:
            assert r.status_code == 429
            assert r.headers["Retry-After"] == "5"
            assert r.headers["RateLimit-Remaining"] == "0"
            assert r.headers["X-Request-ID"]
            assert r.json()["error"] == {
                "code": "TOO_MANY_REQUESTS",
                "message": "Rate limit exceeded",
                "details": [],
            }

    assert (await client.get(ME, headers=auth("other_customer"))).status_code == 200
    assert (await client.get(ME, headers=headers)).status_code == 429
    monkeypatch.setattr(rate_limit, "monotonic", lambda: 120)
    fresh = await client.get(ME, headers=headers)
    assert fresh.status_code == 200
    assert fresh.headers["RateLimit-Remaining"] == "2"


async def test_support_has_a_separate_quota(client, auth):
    headers = auth()
    # Exercise the default limit without invoking an AI provider.
    for i in range(61):
        r = await client.post("/api/support/ask", headers=headers, json={})
        assert r.status_code == (422 if i < 60 else 429)
        assert r.headers["RateLimit-Limit"] == "60"
    me = await client.get(ME, headers=headers)
    assert me.headers["RateLimit-Remaining"] == "1799"


async def test_public_limits_are_independent(app, client, auth, monkeypatch):
    monkeypatch.setattr(
        app.state.settings, "webhook_secret", SecretStr("test-provider")
    )
    for group in ("payment", "invalid_auth"):
        monkeypatch.setitem(rate_limit.LIMITS, group, 1)
    assert (await client.get(ME)).status_code == 401
    forged = {"X-Forwarded-For": "192.0.2.15"}
    assert (await client.get(ME, headers=forged)).status_code == 429
    assert (await client.get(ME, headers=auth())).status_code == 200
    for expected in (401, 429):
        r = await client.post("/api/payments/webhook", json={})
        assert r.status_code == expected
    for path in ("/", "/health", "/docs", "/openapi.json"):
        response = await client.get(path)
        assert response.status_code == 200
        assert "RateLimit-Limit" not in response.headers


async def test_tracking_limit_before_stream(client, placed, auth, app, monkeypatch):
    monkeypatch.setitem(rate_limit.LIMITS, "actor", 1)
    # The checkout has consumed the only request in this minute.
    r = await client.get(placed.headers["location"] + "/track", headers=auth())
    assert r.status_code == 429
    assert r.headers["content-type"] == "application/json"
    assert not app.state.updates._listeners


async def test_openapi_rate_limit_responses(app):
    for path, operations in app.openapi()["paths"].items():
        for operation in operations.values():
            responses = operation["responses"]
            if path.startswith("/api/"):
                assert "Retry-After" in responses["429"]["headers"]
                assert set(responses["429"]["content"]) == {"application/json"}
            else:
                assert "429" not in responses
