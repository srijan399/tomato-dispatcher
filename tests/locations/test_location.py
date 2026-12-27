import asyncio
from uuid import uuid4

import pytest
from psycopg.errors import CheckViolation, ForeignKeyViolation

from backend.locations.coordinates import Coordinates
from backend.locations.store import upsert_location

pytestmark = pytest.mark.anyio
POINT = {"lat": 12.9716, "lng": 77.5946}


@pytest.fixture
def rider(order_actors):
    return order_actors["rider"]


@pytest.fixture
def url(rider):
    return f"/api/riders/{rider.id}/location"


async def locations(db, rider):
    rows = await db.execute(
        """SELECT ST_Y(position::geometry), ST_X(position::geometry), received_at
           FROM rider_locations WHERE rider_id = %s""",
        (rider.id,),
    )
    return await rows.fetchall()


async def test_latest_ping_replaces_point_and_refreshes_time(
    client, url, auth, rider, db
):
    last = None
    for point in (
        POINT,
        {"lat": -33.86, "lng": 151.21},
        {"lat": -33.86, "lng": 151.21},
    ):
        response = await client.post(url, headers=auth("rider"), json=point)
        assert response.status_code == 200
        assert response.json() == {"updated": True}
        ((lat, lng, received),) = await locations(db, rider)
        assert (lat, lng) == pytest.approx((point["lat"], point["lng"]))
        assert received.tzinfo is not None
        if last is not None:
            assert received > last
        last = received


@pytest.mark.parametrize("lat,lng", [(-90, -180), (90, 180), (0, 0)])
async def test_coordinate_limits(client, auth, url, lat, lng):
    response = await client.post(
        url, headers=auth("rider"), json={"lat": lat, "lng": lng}
    )
    assert response.status_code == 200


@pytest.mark.parametrize(
    "body,fields",
    [
        ({}, {"lat", "lng"}),
        ({"lat": -91, "lng": 181}, {"lat", "lng"}),
        ({"lat": 91, "lng": -181}, {"lat", "lng"}),
        ({"lat": "12", "lng": False}, {"lat", "lng"}),
        (POINT | {"received_at": "2099-01-01T00:00:00Z"}, {"received_at"}),
        (POINT | {"rider_id": str(uuid4())}, {"rider_id"}),
    ],
)
async def test_bad_ping_cannot_move_or_refresh_rider(
    client, auth, rider, url, db, body, fields
):
    valid = await client.post(url, headers=auth("rider"), json=POINT)
    assert valid.status_code == 200
    before = await locations(db, rider)
    response = await client.post(url, headers=auth("rider"), json=body)
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert {detail["field"] for detail in error["details"]} == fields
    assert await locations(db, rider) == before


@pytest.mark.parametrize("who", ["customer", "restaurant", "admin", "other_rider"])
async def test_only_own_rider_can_ping(client, auth, db, who, order_actors):
    # Non-riders try their own ID. A second rider tries someone else's ID.
    target = order_actors["rider" if who == "other_rider" else who]
    url = f"/api/riders/{target.id}/location"
    response = await client.post(url, headers=auth(who), json=POINT)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "FORBIDDEN"
    assert await locations(db, target) == []


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer invalid"}])
async def test_ping_requires_authentication(client, url, headers):
    response = await client.post(url, headers=headers, json=POINT)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


async def test_bad_path_and_json(client, auth, url):
    bad_id = await client.post(
        "/api/riders/bad/location", headers=auth("rider"), json=POINT
    )
    assert bad_id.status_code == 422
    bad_json = await client.post(
        url, headers=auth("rider") | {"Content-Type": "application/json"}, content=b"{"
    )
    assert bad_json.status_code == 400


async def test_database_rejects_wrong_role_and_bad_coordinates(db, order_actors, rider):
    sql = "INSERT INTO rider_locations (rider_id, lat, lng) VALUES (%s, %s, %s)"
    with pytest.raises(ForeignKeyViolation):
        async with db.transaction():
            await db.execute(sql, (order_actors["customer"].id, 10, 20))
    with pytest.raises(CheckViolation):
        async with db.transaction():
            await db.execute(sql, (rider.id, 91, 20))


async def test_delayed_ping_cannot_overwrite_newer_position(
    client, auth, url, db, rider, app
):
    async with asyncio.timeout(10), asyncio.TaskGroup() as group:
        async with app.state.pool.connection() as writer:
            await upsert_location(writer, rider.id, Coordinates(lat=0, lng=0))
            delayed = group.create_task(
                client.post(url, headers=auth("rider"), json=POINT)
            )
            # Wait until the incoming upsert is blocked on this uncommitted row.
            while True:
                locks = await writer.execute(
                    """SELECT 1 FROM pg_locks WHERE NOT granted
                       AND transactionid = pg_current_xact_id()::xid"""
                )
                if await locks.fetchone():
                    break
                await asyncio.sleep(0.01)
            assert await upsert_location(writer, rider.id, Coordinates(lat=51, lng=-1))
            newest = await locations(writer, rider)

    assert delayed.result().status_code == 200
    assert delayed.result().json() == {"updated": False}
    assert await locations(db, rider) == newest


async def test_concurrent_first_pings_keep_one_point_per_rider(
    client, auth, order_actors, db
):
    riders = [("rider", 10), ("other_rider", 20)]
    async with asyncio.timeout(10), asyncio.TaskGroup() as group:
        tasks = []
        for who, lat in riders:
            url = f"/api/riders/{order_actors[who].id}/location"
            for lng in range(3):
                ping = client.post(
                    url, headers=auth(who), json={"lat": lat, "lng": lng}
                )
                tasks.append(group.create_task(ping))
    assert all(t.result().status_code == 200 for t in tasks)
    for who, lat in riders:
        ((stored_lat, stored_lng, _),) = await locations(db, order_actors[who])
        assert stored_lat == lat
        assert stored_lng in range(3)


async def test_location_contract(client):
    paths = (await client.get("/openapi.json")).json()["paths"]
    operation = paths["/api/riders/{id}/location"]["post"]
    assert operation["security"] == [{"BearerAuth": []}]
    assert operation["requestBody"]["required"]
    assert {"200", "400", "401", "403", "422"} <= operation["responses"].keys()
