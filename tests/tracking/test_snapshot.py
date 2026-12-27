from uuid import uuid4

import pytest

from backend.locations.coordinates import Coordinates
from backend.locations.store import upsert_location
from backend.orders.store import OrderStatus, get_order, record_status
from backend.tracking.snapshot import get_snapshot

pytestmark = pytest.mark.anyio


async def test_before_pickup_includes_both_legs(assigned, db, order_actors):
    rider = order_actors["rider"].id
    order = await get_order(db, assigned)
    await upsert_location(db, rider, order.dropoff)
    first = await get_snapshot(db, assigned, order.customer_id)
    assert first.status == "READY" and first.rider_id == rider
    assert first.location == order.dropoff
    assert first.location_at.tzinfo is not None
    await upsert_location(db, rider, order.pickup)
    second = await get_snapshot(db, assigned, order.customer_id)
    assert second.location == order.pickup
    assert second.location_at > first.location_at
    assert 1000 < second.eta_seconds < 1100
    assert first.eta_seconds in (2 * second.eta_seconds, 2 * second.eta_seconds - 1)


async def test_after_pickup_direct_route_and_arrival(assigned, db, order_actors):
    rider = order_actors["rider"].id
    order = await get_order(db, assigned)
    await record_status(db, assigned, OrderStatus.PICKED_UP, rider)
    # 0.01 degrees of latitude here is about 1,106 metres.
    point = Coordinates(lat=order.dropoff.lat + 0.01, lng=order.dropoff.lng)
    await upsert_location(db, rider, point)
    moving = await get_snapshot(db, assigned, order.customer_id)
    assert moving.eta_seconds == 222
    await upsert_location(db, rider, order.dropoff)
    arrived = await get_snapshot(db, assigned, order.customer_id)
    assert arrived.eta_seconds == 0
    assert arrived.status == "PICKED_UP"


async def test_missing_assignment_and_wrong_customer(ready, db, order_actors):
    owner = order_actors["customer"].id
    snapshot = await get_snapshot(db, ready, owner)
    assert snapshot.order_id == ready and snapshot.status == "READY"
    assert snapshot.rider_id is snapshot.location is snapshot.eta_seconds is None
    assert await get_snapshot(db, ready, order_actors["other_customer"].id) is None
    assert await get_snapshot(db, uuid4(), owner) is None


@pytest.mark.parametrize("age", [None, 60, 90])
async def test_missing_or_stale_ping(assigned, db, order_actors, age):
    rider = order_actors["rider"].id
    order = await get_order(db, assigned)
    if age is not None:
        await db.execute(
            """INSERT INTO rider_locations (rider_id, lat, lng, received_at)
               VALUES (%s, 12.97, 77.59,
                       statement_timestamp() - %s * interval '1 second')""",
            (rider, age),
        )
    stale = await get_snapshot(db, assigned, order.customer_id)
    assert stale.rider_id == rider
    assert stale.location is stale.location_at is stale.eta_seconds is None
    await upsert_location(db, rider, order.pickup)
    assert (await get_snapshot(db, assigned, order.customer_id)).eta_seconds > 0


@pytest.mark.parametrize("terminal,eta", [("CANCELLED", None), ("DELIVERED", 0)])
async def test_terminal_orders_hide_rider(
    assigned, change, order_actors, db, terminal, eta
):
    rider = order_actors["rider"].id
    order = await get_order(db, assigned)
    await upsert_location(db, rider, order.pickup)
    if terminal == "DELIVERED":
        assert (await change("PICKED_UP", "rider")).status_code == 200
        assert (await change(terminal, "rider")).status_code == 200
    else:
        assert (await change(terminal)).status_code == 200
    snapshot = await get_snapshot(db, assigned, order.customer_id)
    assert snapshot.status == terminal
    assert snapshot.rider_id is snapshot.location is snapshot.location_at is None
    assert snapshot.eta_seconds == eta
