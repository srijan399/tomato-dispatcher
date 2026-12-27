import asyncio
import json
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest

pytestmark = pytest.mark.anyio


@asynccontextmanager
async def stream(app, order_id, headers):
    """Read individual ASGI chunks. HTTPX's in-process transport buffers until EOF."""
    scope = {
        "type": "http",
        "method": "GET",
        "path": f"/api/orders/{order_id}/track",
        "query_string": b"",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
    }
    outgoing = asyncio.Queue()
    disconnected = asyncio.Event()

    async def receive():
        await disconnected.wait()
        return {"type": "http.disconnect"}

    async def read():
        return (await asyncio.wait_for(outgoing.get(), 3))["body"]

    task = asyncio.create_task(app(scope, receive, outgoing.put))
    try:
        start = await asyncio.wait_for(outgoing.get(), 3)
        assert start["status"] == 200
        response = dict(start["headers"])
        assert response[b"content-type"].startswith(b"text/event-stream")
        assert response[b"cache-control"] == b"no-cache"
        assert response[b"x-accel-buffering"] == b"no"
        assert response[b"x-request-id"]
        yield read
    finally:
        disconnected.set()
        await asyncio.wait_for(task, 3)
        assert str(order_id) not in app.state.updates._listeners


async def event(read, expected):
    body = (await read()).decode()
    assert body.endswith("\n\n")
    name, data = body.strip().splitlines()
    assert name == f"event: {expected}"
    return json.loads(data.removeprefix("data: "))


@pytest.mark.parametrize(
    "who", [None, "other_customer", "restaurant", "rider", "admin"]
)
async def test_authorization_before_stream(placed, auth, client, who, app):
    response = await client.get(
        placed.headers["location"] + "/track", headers=auth(who) if who else {}
    )
    assert response.status_code == (403 if who else 401)
    assert response.headers["content-type"] == "application/json"
    assert response.json()["error"]["code"] == ("FORBIDDEN" if who else "UNAUTHORIZED")
    assert placed.json()["id"] not in response.text
    assert not app.state.updates._listeners


@pytest.mark.parametrize("key,code", [(uuid4(), 404), ("bad", 422)])
async def test_invalid_or_unknown_order(client, auth, key, code):
    result = await client.get(f"/api/orders/{key}/track", headers=auth())
    assert result.status_code == code
    assert isinstance(result.json()["error"]["details"], list)


async def test_status_cancel_and_reconnect(paid, change, auth, app):
    key = paid.json()["id"]
    async with stream(app, key, auth()) as read:
        first = await event(read, "snapshot")
        assert first == {
            "order_id": key,
            "status": "PLACED",
            "rider_id": None,
            "location": None,
            "location_at": None,
            "eta_seconds": None,
        }
        assert (await change("ACCEPTED")).status_code == 200
        assert (await event(read, "update"))["status"] == "ACCEPTED"
    assert (await change("READY")).status_code == 200
    async with stream(app, key, auth()) as read:
        assert (await event(read, "snapshot"))["status"] == "READY"
        assert (await change("CANCELLED")).status_code == 200
        assert (await event(read, "update"))["status"] == "CANCELLED"
        assert await read() == b""
    async with stream(app, key, auth()) as read:
        assert (await event(read, "snapshot"))["status"] == "CANCELLED"
        assert await read() == b""


async def test_location_eta_pickup_and_delivery(
    assigned, auth, client, change, app, order_actors
):
    rider = order_actors["rider"].id
    url = f"/api/riders/{rider}/location"
    async with stream(app, assigned, auth()) as read:
        initial = await event(read, "snapshot")
        assert initial["rider_id"] == str(rider) and initial["eta_seconds"] is None
        point = {"lat": 12.924, "lng": 77.601}
        assert (
            await client.post(url, headers=auth("rider"), json=point)
        ).status_code == 200
        moving = await event(read, "update")
        assert moving["location"] == point and moving["location_at"]
        assert (await change("PICKED_UP", "rider")).status_code == 200
        pickup = await event(read, "update")
        assert pickup["status"] == "PICKED_UP"
        assert 0 < pickup["eta_seconds"] < moving["eta_seconds"]
        assert (await change("DELIVERED", "rider")).status_code == 200
        final = await event(read, "update")
        assert final["status"] == "DELIVERED" and final["eta_seconds"] == 0
        assert final["location"] is final["rider_id"] is None
        assert await read() == b""


async def test_silent_rider_becomes_stale(assigned, app, order_actors, auth):
    async with app.state.pool.connection() as conn:
        await conn.execute(
            """INSERT INTO rider_locations (rider_id, lat, lng, received_at)
               VALUES (%s, 12.97, 77.59, clock_timestamp() - interval '59 seconds')""",
            (order_actors["rider"].id,),
        )
    async with stream(app, assigned, auth()) as read:
        assert (await event(read, "snapshot"))["eta_seconds"] > 0
        stale = await event(read, "update")
        assert stale["location"] is stale["location_at"] is stale["eta_seconds"] is None


async def test_idle_heartbeat_and_disconnect(ready, auth, app, monkeypatch):
    monkeypatch.setattr("fastapi.routing._PING_INTERVAL", 0.1)
    async with stream(app, ready, auth()) as read:
        await event(read, "snapshot")
        assert await read() == b": ping\n\n"
        stats = app.state.pool.get_stats()
        assert stats["pool_available"] == stats["pool_size"]


async def test_tracking_openapi(client):
    paths = (await client.get("/openapi.json")).json()["paths"]
    route = paths["/api/orders/{id}/track"]["get"]
    assert route["security"] == [{"BearerAuth": []}]
    assert set(route["responses"]["200"]["content"]) == {"text/event-stream"}
    for code in ("401", "403", "404", "422", "4XX", "5XX"):
        content = route["responses"][code]["content"]
        assert set(content) == {"application/json"}
        assert content["application/json"]["schema"]["$ref"].endswith("/ErrorResponse")


async def test_stream_closes_on_token_expiry(ready, auth, app, client):
    app.state.settings.jwt_ttl_seconds = 2
    headers = auth()
    async with stream(app, ready, headers) as read:
        await event(read, "snapshot")
        assert await read() == b""
    response = await client.get(f"/api/orders/{ready}/track", headers=headers)
    assert response.status_code == 401
