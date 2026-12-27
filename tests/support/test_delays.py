from uuid import uuid4

import pytest

from backend.dispatch.worker import process_one
from backend.locations.store import upsert_location
from backend.orders.store import get_order
from backend.support.delays import classify_delay
from backend.support.facts import get_order_facts

pytestmark = pytest.mark.anyio


@pytest.fixture
def report(client, auth, placed):
    async def read():
        response = await client.get(
            placed.headers["location"] + "/delay", headers=auth("admin")
        )
        assert response.status_code == 200
        return response.json()

    return read


async def test_access(client, placed, auth):
    path = placed.headers["location"] + "/delay"
    assert (await client.get(path)).status_code == 401
    for role in ("customer", "restaurant", "rider"):
        assert (await client.get(path, headers=auth(role))).status_code == 403
    for order_id, code in [(uuid4(), 404), ("invalid", 422)]:
        response = await client.get(
            f"/api/orders/{order_id}/delay", headers=auth("admin")
        )
        assert response.status_code == code
        assert isinstance(response.json()["error"]["details"], list)


async def test_unpaid_and_cancelled(report, change):
    assert (await report())["reason"] == "PAYMENT_PENDING"
    assert (await change("CANCELLED")).status_code == 200
    assert (await report())["reason"] is None


async def test_paid_until_dispatch(paid, report, change):
    assert (await report())["reason"] == "RESTAURANT_ACCEPTANCE_PENDING"
    assert (await change("ACCEPTED")).status_code == 200
    assert (await report())["reason"] == "PREPARATION_PENDING"
    assert (await change("READY")).status_code == 200
    assert (await report())["reason"] == "DISPATCH_PENDING"


async def test_worker_retry_and_expiration(ready, order_actors, db):
    async def reason():
        return classify_delay(
            await get_order_facts(db, order_actors["customer"], ready)
        )

    assert await process_one(db, 5000) == ready
    assert await reason() == "RIDER_SEARCH"
    await upsert_location(
        db, order_actors["rider"].id, (await get_order(db, ready)).pickup
    )
    await db.execute(
        "UPDATE dispatch_jobs SET due_at = now() WHERE order_id = %s", (ready,)
    )
    assert await process_one(db, 5000) == ready
    assert await reason() == "OFFER_PENDING"
    await db.execute(
        """UPDATE offers SET created_at = now() - interval '30 seconds',
                        expires_at = now() WHERE order_id = %s""",
        (ready,),
    )
    assert await reason() == "OFFER_EXPIRED"
    row = await db.execute("SELECT status FROM offers WHERE order_id = %s", (ready,))
    assert await row.fetchone() == ("PENDING",)


async def test_assigned_through_delivery(assigned, app, order_actors, report, change):
    assert (await report())["reason"] == "LOCATION_UNAVAILABLE"
    async with app.state.pool.connection() as conn:
        order = await get_order(conn, assigned)
        await upsert_location(conn, order_actors["rider"].id, order.pickup)
    assert (await report())["reason"] == "PICKUP_PENDING"
    assert (await change("PICKED_UP", "rider")).status_code == 200
    moving = await report()
    assert moving["reason"] == "UNKNOWN" and moving["eta_seconds"] > 0
    assert (await change("DELIVERED", "rider")).status_code == 200
    done = await report()
    assert done["reason"] is None and done["eta_seconds"] == 0
