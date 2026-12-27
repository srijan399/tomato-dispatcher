from uuid import uuid4

import pytest
from psycopg.errors import CheckViolation, UniqueViolation
from pydantic import ValidationError

from backend.auth.actors import Actor, Role, get_actor, insert_actor


@pytest.mark.parametrize(
    "values",
    [
        {"role": "driver"},
        {"role": "rider"},
        {"role": "rider", "capacity": 0},
        {"role": "rider", "capacity": -1},
        {"role": "rider", "capacity": True},
        {"role": "rider", "capacity": 1.5},
        {"role": "rider", "capacity": 2**31},
        {"role": "customer", "capacity": 1},
        {"role": "admin", "lat": 0, "lng": 0},
        {"role": "restaurant", "lat": 0},
        {"role": "restaurant", "lat": 91, "lng": 0},
        {"role": "restaurant", "lat": 0, "lng": -181},
        {"role": "restaurant", "lat": float("nan"), "lng": 0},
        {"role": "restaurant", "lat": 0, "lng": 0, "capacity": 1},
    ],
)
def test_invalid_actor(values):
    with pytest.raises(ValidationError):
        Actor(**values)


@pytest.mark.anyio
async def test_actor_round_trip_and_pickup(db):
    actors = [
        Actor(role=Role.CUSTOMER),
        Actor(role="restaurant", lat=12.97, lng=77.59),
        Actor(role=Role.RIDER, capacity=2),
        Actor(role=Role.ADMIN),
    ]
    for actor in actors:
        await insert_actor(db, actor)
        assert await get_actor(db, actor.id) == actor
    assert len({actor.id for actor in actors}) == 4
    assert await get_actor(db, uuid4()) is None

    cursor = await db.execute(
        """
        SELECT ST_Distance(pickup, 'SRID=4326;POINT(77.59 12.97)'::geography)
        FROM actors WHERE id = %s
        """,
        (actors[1].id,),
    )
    assert await cursor.fetchone() == (0.0,)
    cursor = await db.execute(
        "SELECT count(*) FROM actors WHERE id = ANY(%s) AND pickup IS NOT NULL",
        ([actor.id for actor in actors],),
    )
    assert await cursor.fetchone() == (1,)


@pytest.mark.anyio
async def test_duplicate_actor_id_fails(db):
    actor = Actor(role="customer")
    await insert_actor(db, actor)
    with pytest.raises(UniqueViolation):
        async with db.transaction():
            await insert_actor(db, actor)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("role", "capacity", "lat", "lng"),
    [
        ("driver", None, None, None),
        ("rider", None, None, None),
        ("rider", 0, None, None),
        ("rider", -1, None, None),
        ("customer", 1, None, None),
        ("rider", 2, 0, 0),
        ("admin", None, 10, None),
        ("restaurant", 2, 0, 0),
        ("restaurant", None, None, 0),
        ("restaurant", None, 0, None),
        ("restaurant", None, -91, 0),
        ("restaurant", None, 0, 181),
        ("restaurant", None, 0, float("nan")),
    ],
)
async def test_database_rejects_invalid_actors(db, role, capacity, lat, lng):
    with pytest.raises(CheckViolation):
        async with db.transaction():
            await db.execute(
                "INSERT INTO actors (role, capacity, lat, lng) VALUES (%s, %s, %s, %s)",
                (role, capacity, lat, lng),
            )
