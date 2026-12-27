from uuid import uuid4

import pytest
from psycopg.errors import CheckViolation, ForeignKeyViolation, UniqueViolation
from pydantic import ValidationError

from backend.auth.actors import Actor, insert_actors
from backend.orders.store import (
    NewOrder,
    OrderStatus,
    get_order,
    get_status_history,
    insert_order,
)

DROPOFF = {"lat": 12.923, "lng": 77.601}


@pytest.mark.parametrize("total", [0, -1, 1.5, 10.0, True, "100", None, 2**63])
def test_invalid_total(total):
    with pytest.raises(ValidationError, match="total"):
        NewOrder(restaurant_id=uuid4(), total=total, dropoff=DROPOFF)


@pytest.mark.parametrize("field", ["customer_id", "pickup", "status", "id"])
def test_server_fields_cannot_be_supplied(field):
    with pytest.raises(ValidationError, match="extra_forbidden"):
        NewOrder(restaurant_id=uuid4(), total=1, dropoff=DROPOFF, **{field: "spoof"})


@pytest.mark.parametrize(
    "dropoff", [{"lat": 0}, {"lat": -91, "lng": 0}, {"lat": 0, "lng": 181}]
)
def test_invalid_dropoff(dropoff):
    with pytest.raises(ValidationError, match="dropoff"):
        NewOrder(restaurant_id=uuid4(), total=100, dropoff=dropoff)


@pytest.fixture
async def parties(db):
    customer = Actor(role="customer")
    restaurant = Actor(role="restaurant", lat=12.97, lng=77.59)
    await insert_actors(db, [customer, restaurant])
    return customer.id, restaurant.id


@pytest.mark.anyio
async def test_placement_and_initial_history(db, parties):
    customer, restaurant = parties
    draft = NewOrder(restaurant_id=restaurant, total=1299, dropoff=DROPOFF)
    order = await insert_order(db, customer, draft)
    assert order.customer_id == customer
    assert order.restaurant_id == restaurant
    assert order.total == 1299
    assert order.status == OrderStatus.PLACED
    assert order.created_at == order.updated_at
    assert order.created_at.tzinfo is not None
    assert order.pickup.model_dump() == {"lat": 12.97, "lng": 77.59}
    assert order.dropoff.model_dump() == DROPOFF
    assert await get_order(db, order.id) == order
    assert await get_order(db, uuid4()) is None
    history = await get_status_history(db, order.id)
    assert len(history) == 1
    assert history[0].order_id == order.id
    assert history[0].actor_id == customer
    assert history[0].status == OrderStatus.PLACED
    assert history[0].changed_at == order.created_at


@pytest.mark.anyio
async def test_existing_order_keeps_original_pickup(db, parties):
    customer, restaurant = parties
    draft = NewOrder(restaurant_id=restaurant, total=1, dropoff=DROPOFF)
    first = await insert_order(db, customer, draft)
    await db.execute("UPDATE actors SET lat=10, lng=20 WHERE id=%s", (restaurant,))
    second = await insert_order(db, customer, draft)
    assert second.pickup.model_dump() == {"lat": 10, "lng": 20}
    assert await get_order(db, first.id) == first
    cursor = await db.execute(
        """
        SELECT ST_Distance(pickup, 'SRID=4326;POINT(77.59 12.97)'::geography),
               ST_Distance(dropoff, 'SRID=4326;POINT(77.601 12.923)'::geography)
        FROM orders WHERE id = %s
        """,
        (first.id,),
    )
    assert await cursor.fetchone() == (0.0, 0.0)


@pytest.mark.anyio
async def test_order_and_history_roll_back_together(db, parties):
    customer, restaurant = parties
    draft = NewOrder(restaurant_id=restaurant, total=500, dropoff=DROPOFF)
    async with db.transaction(force_rollback=True):
        order = await insert_order(db, customer, draft)
        assert len(await get_status_history(db, order.id)) == 1
    assert await get_order(db, order.id) is None
    assert await get_status_history(db, order.id) == []


@pytest.mark.anyio
async def test_only_one_placement_per_order(db, parties):
    customer, restaurant = parties
    draft = NewOrder(restaurant_id=restaurant, total=500, dropoff=DROPOFF)
    order = await insert_order(db, customer, draft)
    with pytest.raises(UniqueViolation):
        async with db.transaction():
            await db.execute(
                """
                INSERT INTO order_status_history (order_id, actor_id, status)
                VALUES (%s, %s, 'PLACED')
                """,
                (order.id, customer),
            )


@pytest.mark.anyio
@pytest.mark.parametrize(
    "invalid",
    ["unknown_customer", "wrong_customer", "unknown_restaurant", "wrong_restaurant"],
)
async def test_party_foreign_keys(db, parties, invalid):
    customer, restaurant = parties
    if invalid == "unknown_customer":
        customer = uuid4()
    elif invalid == "wrong_customer":
        customer = restaurant
    elif invalid == "unknown_restaurant":
        restaurant = uuid4()
    else:
        restaurant = customer
    draft = NewOrder(restaurant_id=restaurant, total=500, dropoff=DROPOFF)
    with pytest.raises(ForeignKeyViolation):
        async with db.transaction():
            await insert_order(db, customer, draft)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("total", "lat", "lng", "status"),
    [
        (0, 0, 0, "PLACED"),
        (-1, 0, 0, "PLACED"),
        (1, 91, 0, "PLACED"),
        (1, 0, -181, "PLACED"),
        (1, 0, 0, "READY"),
    ],
)
async def test_database_rejects_invalid_placement(db, parties, total, lat, lng, status):
    with pytest.raises(CheckViolation):
        async with db.transaction():
            await db.execute(
                """
                INSERT INTO orders
                (customer_id, restaurant_id, total, dropoff_lat, dropoff_lng, status)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (*parties, total, lat, lng, status),
            )


@pytest.mark.anyio
async def test_order_status_values_match_postgres(db):
    cursor = await db.execute("SELECT unnest(enum_range(NULL::order_status))::text")
    assert {s for (s,) in await cursor.fetchall()} == {s.value for s in OrderStatus}


@pytest.mark.anyio
@pytest.mark.parametrize("party", ["customer", "restaurant"])
async def test_referenced_party_cannot_change_role(db, parties, party):
    customer, restaurant = parties
    draft = NewOrder(restaurant_id=restaurant, total=500, dropoff=DROPOFF)
    await insert_order(db, customer, draft)
    actor_id = customer if party == "customer" else restaurant
    with pytest.raises(ForeignKeyViolation):
        async with db.transaction():
            await db.execute(
                "UPDATE actors SET role='admin', lat=NULL, lng=NULL WHERE id=%s",
                (actor_id,),
            )


@pytest.mark.anyio
async def test_failed_history_write_prevents_placement(db, parties):
    customer, restaurant = parties
    draft = NewOrder(restaurant_id=restaurant, total=500, dropoff=DROPOFF)
    # The fixture rolls back this temporary constraint with the rest of the test.
    await db.execute(
        "ALTER TABLE order_status_history ADD CONSTRAINT reject_history "
        "CHECK (false) NOT VALID"
    )
    with pytest.raises(CheckViolation, match="reject_history"):
        async with db.transaction():
            await insert_order(db, customer, draft)
    cursor = await db.execute("SELECT id FROM orders WHERE customer_id=%s", (customer,))
    assert await cursor.fetchall() == []
