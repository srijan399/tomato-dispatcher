import asyncio
from uuid import uuid4

import pytest
from psycopg import AsyncConnection, OperationalError

from backend.dispatch.worker import process_one
from backend.locations.coordinates import Coordinates
from backend.locations.store import upsert_location
from backend.orders.store import (
    NewOrder,
    OrderStatus,
    get_order,
    insert_order,
    record_status,
)
from backend.tracking.events import order_updates
from backend.tracking.snapshot import get_snapshot

pytestmark = pytest.mark.anyio


async def flush(app):
    """Wait for earlier commits on this listener without relying on sleeps."""
    marker = uuid4()
    with app.state.updates.subscribe(marker) as seen:
        async with app.state.pool.connection() as conn:
            await conn.execute("SELECT pg_notify('order_changes', %s)", (str(marker),))
        await asyncio.wait_for(seen.wait(), 2)


async def test_assignment_movement_and_status(
    ready, app, order_actors, auth, client, change, db
):
    rider = order_actors["rider"].id
    customer = order_actors["customer"].id
    path = f"/api/riders/{rider}"
    headers = auth("rider")
    async with app.state.pool.connection() as worker:
        await upsert_location(worker, rider, (await get_order(worker, ready)).pickup)
        assert await process_one(worker, 5000) == ready
    await flush(app)

    with app.state.updates.subscribe(ready) as changed:
        (offer,) = (await client.get(path + "/offers", headers=headers)).json()[
            "offers"
        ]
        result = await client.post(
            f"{path}/offers/{offer['offer_id']}/accept", headers=headers
        )
        assert result.status_code == 200
        await asyncio.wait_for(changed.wait(), 2)
        changed.clear()
        assigned = await get_snapshot(db, ready, customer)
        assert assigned.status == "READY" and assigned.rider_id == rider
        assert assigned.eta_seconds > 0

        assert (await change("PICKED_UP", "rider")).status_code == 200
        await asyncio.wait_for(changed.wait(), 2)
        changed.clear()
        assert (await get_snapshot(db, ready, customer)).status == "PICKED_UP"

        ping = {"lat": 12.924, "lng": 77.601}
        result = await client.post(path + "/location", headers=headers, json=ping)
        assert result.status_code == 200
        await asyncio.wait_for(changed.wait(), 2)
        changed.clear()
        moving = await get_snapshot(db, ready, customer)
        assert moving.location == Coordinates(**ping)
        assert 0 < moving.eta_seconds < assigned.eta_seconds

        assert (await change("DELIVERED", "rider")).status_code == 200
        await asyncio.wait_for(changed.wait(), 2)
        changed.clear()
        delivered = await get_snapshot(db, ready, customer)
        assert delivered.eta_seconds == 0 and delivered.location is None
        await client.post(path + "/location", headers=headers, json=ping)
        await flush(app)
        assert not changed.is_set()


@pytest.mark.parametrize("kind", ["status", "assignment", "location"])
async def test_publish_only_after_commit(ready, order_actors, app, kind):
    rider = order_actors["rider"].id
    pool = app.state.pool
    if kind == "location":
        async with pool.connection() as conn:
            await assign(conn, ready, rider)
    await flush(app)
    with app.state.updates.subscribe(ready) as changed:
        for rollback in (True, False):
            async with (
                pool.connection() as conn,
                conn.transaction(force_rollback=rollback),
            ):
                if kind == "assignment":
                    await assign(conn, ready, rider)
                elif kind == "status":
                    await record_status(
                        conn,
                        ready,
                        OrderStatus.CANCELLED,
                        order_actors["restaurant"].id,
                    )
                else:
                    await upsert_location(
                        conn, rider, Coordinates(lat=12.97, lng=77.59)
                    )
                await flush(app)
                assert not changed.is_set()
            await flush(app)
            assert changed.is_set() == (not rollback)


async def assign(conn, order, rider):
    await conn.execute(
        "INSERT INTO assignments (order_id, rider_id) VALUES (%s, %s)", (order, rider)
    )


async def test_shared_rider_isolation_and_unsubscribe(
    assigned, app, order_actors, change, db
):
    pool = app.state.pool
    rider = order_actors["rider"].id
    owner = order_actors["other_customer"].id
    restaurant = order_actors["restaurant"].id
    async with pool.connection() as conn:
        draft = NewOrder(
            restaurant_id=restaurant, total=500, dropoff={"lat": 12.98, "lng": 77.62}
        )
        second = await insert_order(conn, owner, draft)
        unrelated = await insert_order(conn, owner, draft)
        for order, who in [
            (second, rider),
            (unrelated, order_actors["other_rider"].id),
        ]:
            await record_status(conn, order.id, OrderStatus.READY, restaurant)
            await assign(conn, order.id, who)
    await flush(app)
    updates = app.state.updates
    with (
        updates.subscribe(assigned) as one,
        updates.subscribe(second.id) as two,
        updates.subscribe(unrelated.id) as other,
    ):
        with updates.subscribe(second.id) as duplicate:
            async with pool.connection() as conn:
                await upsert_location(conn, rider, Coordinates(lat=12.97, lng=77.59))
            await flush(app)
            assert one.is_set() and two.is_set() and duplicate.is_set()
            assert not other.is_set()
            assert await get_snapshot(db, assigned, owner) is None
            assert (await get_snapshot(db, second.id, owner)).location is not None
        for signal in (one, two, duplicate):
            signal.clear()
        assert (await change("CANCELLED")).status_code == 200
        await flush(app)
        assert one.is_set() and not two.is_set() and not other.is_set()
        one.clear()
        async with pool.connection() as conn:
            await upsert_location(conn, rider, Coordinates(lat=12.98, lng=77.59))
        await flush(app)
        assert two.is_set()
        assert not any(s.is_set() for s in (one, duplicate, other))


async def test_ping_commits_after_assignment(ready, app, order_actors, db):
    """A ping may start before acceptance and become visible just after it."""
    rider = order_actors["rider"].id
    customer = order_actors["customer"].id
    point = Coordinates(lat=12.97, lng=77.59)
    await flush(app)
    with app.state.updates.subscribe(ready) as changed:
        async with app.state.pool.connection() as ping:
            await upsert_location(ping, rider, point)
            async with app.state.pool.connection() as assignment:
                await assign(assignment, ready, rider)
            await flush(app)
            assert changed.is_set()
            assert (await get_snapshot(db, ready, customer)).location is None
            changed.clear()
        await flush(app)
        assert changed.is_set()
        assert (await get_snapshot(db, ready, customer)).location == point


async def test_listener_recovers_and_refreshes_subscribers(app, monkeypatch):
    connections = []
    disconnect = asyncio.Event()
    original = AsyncConnection.notifies

    async def interrupt_once(conn):
        connections.append(conn)
        if len(connections) == 1:
            await disconnect.wait()
            raise OperationalError("simulated connection loss")
        async for notification in original(conn):
            yield notification

    monkeypatch.setattr(AsyncConnection, "notifies", interrupt_once)
    key = uuid4()
    async with order_updates(app.state.settings, app.state.pool) as updates:
        with updates.subscribe(key) as signal:
            disconnect.set()
            await asyncio.wait_for(signal.wait(), 4)
            signal.clear()
            async with app.state.pool.connection() as conn:
                await conn.execute("SELECT pg_notify('order_changes', %s)", (str(key),))
            await asyncio.wait_for(signal.wait(), 2)
    assert len(connections) == 2 and all(conn.closed for conn in connections)
