from uuid import UUID

import pytest
from pydantic import ValidationError

from backend.core.config import Settings
from backend.locations.coordinates import Coordinates
from backend.locations.store import nearby_riders, upsert_location

pytestmark = pytest.mark.anyio


@pytest.fixture
def order_id(placed):
    return UUID(placed.json()["id"])


async def ping_at_distance(db, order_id, rider, meters):
    # Project east from the stored pickup, using metres rather than degree offsets.
    cursor = await db.execute(
        """SELECT ST_Y(p::geometry), ST_X(p::geometry)
           FROM (SELECT ST_Project(pickup, %s, radians(90)) AS p
                 FROM orders WHERE id = %s) projected""",
        (meters, order_id),
    )
    lat, lng = await cursor.fetchone()
    await upsert_location(db, rider.id, Coordinates(lat=lat, lng=lng))


async def test_no_locations(order_id, db):
    assert await nearby_riders(db, order_id, 5000) == []


@pytest.mark.parametrize(
    "meters,inside", [(4999.9, True), (5000, True), (5000.1, False)]
)
async def test_radius_boundary(order_id, order_actors, db, meters, inside):
    rider = order_actors["rider"]
    await ping_at_distance(db, order_id, rider, meters)
    results = await nearby_riders(db, order_id, 5000)
    if inside:
        assert [r.rider_id for r in results] == [rider.id]
        assert results[0].distance_m == pytest.approx(meters, abs=0.001)
    else:
        assert results == []


async def test_nearest_first_with_custom_radius(
    order_id, order_actors, db, monkeypatch
):
    monkeypatch.setenv("TOMATO_DISPATCH_RADIUS_M", "750")
    radius = Settings().dispatch_radius_m
    assert radius == 750
    far, near = order_actors["rider"], order_actors["other_rider"]
    await ping_at_distance(db, order_id, far, 1000)
    await ping_at_distance(db, order_id, near, 500)
    # Editing a restaurant after checkout must not move the order's pickup point.
    await db.execute(
        "UPDATE actors SET lat = 0, lng = 0 WHERE id = %s",
        (order_actors["restaurant"].id,),
    )
    results = await nearby_riders(db, order_id, 5000)
    assert [r.rider_id for r in results] == [near.id, far.id]
    assert [r.distance_m for r in results] == pytest.approx([500, 1000])
    assert await nearby_riders(db, order_id, radius) == results[:1]


async def test_equal_distance_uses_rider_id(order_id, order_actors, db):
    ids = sorted([order_actors["rider"].id, order_actors["other_rider"].id])
    for rider_id in reversed(ids):
        await upsert_location(db, rider_id, Coordinates(lat=12.97, lng=77.59))
    results = await nearby_riders(db, order_id, 5000)
    assert [r.rider_id for r in results] == ids
    assert [r.distance_m for r in results] == [0, 0]


async def test_stale_nearest_rider_excluded_until_ping(order_id, order_actors, db):
    near, far = order_actors["rider"], order_actors["other_rider"]
    await ping_at_distance(db, order_id, near, 100)
    await ping_at_distance(db, order_id, far, 800)
    await db.execute(
        "UPDATE rider_locations SET received_at = received_at - interval '60 seconds' "
        "WHERE rider_id = %s",
        (near.id,),
    )
    assert [r.rider_id for r in await nearby_riders(db, order_id, 5000)] == [far.id]
    await ping_at_distance(db, order_id, near, 100)
    results = await nearby_riders(db, order_id, 5000)
    assert [r.rider_id for r in results] == [near.id, far.id]


def test_radius_setting(monkeypatch):
    monkeypatch.delenv("TOMATO_DISPATCH_RADIUS_M", raising=False)
    assert Settings(_env_file=None, db_password="test").dispatch_radius_m == 5000
    for invalid in (0, -1):
        with pytest.raises(ValidationError, match="dispatch_radius_m"):
            Settings(_env_file=None, db_password="test", dispatch_radius_m=invalid)
