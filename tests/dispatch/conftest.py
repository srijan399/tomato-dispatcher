import pytest

from backend.dispatch.worker import process_one
from backend.locations.store import upsert_location
from backend.orders.store import (
    NewOrder,
    OrderStatus,
    get_order,
    insert_order,
    record_status,
)


@pytest.fixture
def url(order_actors):
    return f"/api/riders/{order_actors['rider'].id}/offers"


@pytest.fixture
async def offered(ready, app, order_actors):
    async with app.state.pool.connection() as conn:
        await upsert_location(
            conn, order_actors["rider"].id, (await get_order(conn, ready)).pickup
        )
        assert await process_one(conn, 5000) == ready
        row = await conn.execute("SELECT id FROM offers WHERE order_id = %s", (ready,))
        return (await row.fetchone())[0]


@pytest.fixture
def accept(client, auth, url, offered):
    async def post(who="rider"):
        return await client.post(
            f"{url}/{offered}/accept", headers=auth(who) if who else {}
        )

    return post


@pytest.fixture
def queue_order():
    async def create(conn, ready):
        order = await get_order(conn, ready)
        second = await insert_order(
            conn,
            order.customer_id,
            NewOrder(
                restaurant_id=order.restaurant_id,
                total=850,
                dropoff=order.dropoff,
            ),
        )
        await record_status(conn, second.id, OrderStatus.READY, order.restaurant_id)
        return second

    return create


@pytest.fixture
def another_offer(queue_order):
    async def create(conn, ready):
        second = await queue_order(conn, ready)
        assert await process_one(conn, 5000) == second.id
        return second

    return create
