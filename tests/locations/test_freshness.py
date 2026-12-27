from datetime import timedelta

import pytest
from psycopg import sql

from backend.locations.coordinates import Coordinates
from backend.locations.store import is_online, upsert_location

pytestmark = pytest.mark.anyio
POINT = Coordinates(lat=12.97, lng=77.59)


@pytest.mark.parametrize(
    "age,expected", [(59.9, True), (59.999999, True), (60, False), (61, False)]
)
async def test_freshness_boundary(order_actors, db, age, expected):
    rider_id = order_actors["rider"].id
    await upsert_location(db, rider_id, POINT)
    # One PostgreSQL command message gives both statements the same clock value.
    query = sql.SQL("""
        UPDATE rider_locations SET received_at = statement_timestamp() - {age}
        WHERE rider_id = {rider};
        SELECT EXISTS (SELECT FROM online_rider_locations WHERE rider_id = {rider})
    """).format(age=sql.Literal(timedelta(seconds=age)), rider=sql.Literal(rider_id))
    cursor = await db.execute(query)
    assert cursor.nextset()
    assert await cursor.fetchone() == (expected,)


async def test_new_ping_restores_offline_rider(order_actors, db):
    rider_id = order_actors["rider"].id
    assert not await is_online(db, rider_id)
    await upsert_location(db, rider_id, POINT)
    assert await is_online(db, rider_id)
    await db.execute(
        """UPDATE rider_locations SET received_at = received_at - interval '61 seconds'
           WHERE rider_id = %s""",
        (rider_id,),
    )
    assert not await is_online(db, rider_id)
    await upsert_location(db, rider_id, POINT)
    assert await is_online(db, rider_id)
