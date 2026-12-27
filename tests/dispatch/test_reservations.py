import asyncio
from datetime import timedelta

import pytest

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

pytestmark = pytest.mark.anyio


async def another_order(conn, actors):
    order = await insert_order(
        conn,
        actors["customer"].id,
        NewOrder(
            restaurant_id=actors["restaurant"].id,
            total=850,
            dropoff={"lat": 12.92, "lng": 77.60},
        ),
    )
    await record_status(conn, order.id, OrderStatus.READY, order.restaurant_id)
    return order.id


async def pending(conn, order_id):
    rows = await conn.execute(
        """SELECT rider_id, expires_at - created_at, expires_at = due_at
           FROM offers JOIN dispatch_jobs USING (order_id)
           WHERE order_id = %s AND status = 'PENDING'""",
        (order_id,),
    )
    return await rows.fetchall()


async def test_retry_then_offer_once(ready, order_actors, db):
    rider = order_actors["rider"].id
    await process_one(db, 5000)
    assert await pending(db, ready) == []
    retry = await db.execute(
        """SELECT due_at - statement_timestamp() FROM dispatch_jobs
           WHERE order_id = %s""",
        (ready,),
    )
    assert timedelta(seconds=1) < (await retry.fetchone())[0] <= timedelta(seconds=2)

    await upsert_location(db, rider, (await get_order(db, ready)).pickup)
    assert await process_one(db, 5000) is None
    for _ in range(2):
        await db.execute(
            "UPDATE dispatch_jobs SET due_at = now() WHERE order_id = %s",
            (ready,),
        )
        assert await process_one(db, 5000) == ready
        assert await pending(db, ready) == [(rider, timedelta(seconds=30), True)]
    rows = await db.execute("SELECT id FROM offers WHERE order_id = %s", (ready,))
    assert len(await rows.fetchall()) == 1


async def test_nearest_full_with_assignment_and_offer(assigned, order_actors, db):
    near = order_actors["rider"].id
    far = order_actors["other_rider"].id
    await upsert_location(db, near, (await get_order(db, assigned)).pickup)
    await upsert_location(db, far, Coordinates(lat=12.971, lng=77.59))
    assert await process_one(db, 5000) == assigned
    for rider in (near, far):
        order_id = await another_order(db, order_actors)
        assert await process_one(db, 5000) == order_id
        assert await pending(db, order_id) == [(rider, timedelta(seconds=30), True)]


@pytest.mark.parametrize("state", ["offline", "outside", "expired", "released"])
async def test_eligibility(ready, order_actors, db, state):
    rider = order_actors["rider"].id
    await db.execute("UPDATE actors SET capacity = 1 WHERE id = %s", (rider,))
    pickup = (await get_order(db, ready)).pickup
    point = Coordinates(lat=13.1, lng=77.59) if state == "outside" else pickup
    await upsert_location(db, rider, point)
    if state == "offline":
        await db.execute(
            """UPDATE rider_locations SET received_at = now() - interval '60 seconds'
               WHERE rider_id = %s""",
            (rider,),
        )
    elif state == "expired":
        await db.execute(
            """INSERT INTO offers (order_id, rider_id, created_at, expires_at)
               VALUES (%s, %s, now() - interval '30 seconds', now())""",
            (await another_order(db, order_actors), rider),
        )
    elif state == "released":
        await db.execute(
            """INSERT INTO assignments (order_id, rider_id, released_at)
               VALUES (%s, %s, now())""",
            (await another_order(db, order_actors), rider),
        )
    assert await process_one(db, 5000) == ready
    expected = (
        []
        if state in ("offline", "outside")
        else [(rider, timedelta(seconds=30), True)]
    )
    assert await pending(db, ready) == expected


async def test_cancellation_frees_reservation(ready, order_actors, app, change, db):
    rider = order_actors["rider"].id
    async with app.state.pool.connection() as worker:
        await worker.execute("UPDATE actors SET capacity = 1 WHERE id = %s", (rider,))
        await upsert_location(worker, rider, (await get_order(worker, ready)).pickup)
        await process_one(worker, 5000)
    assert (await change("CANCELLED")).status_code == 200
    rows = await db.execute("SELECT status FROM offers WHERE order_id = %s", (ready,))
    assert await rows.fetchall() == [("CANCELLED",)]
    next_id = await another_order(db, order_actors)
    assert await process_one(db, 5000) == next_id
    assert await pending(db, next_id) == [(rider, timedelta(seconds=30), True)]


@pytest.mark.parametrize("capacity", [1, 2])
async def test_two_workers_recheck_after_rider_lock(ready, order_actors, app, capacity):
    pool = app.state.pool
    rider = order_actors["rider"].id
    async with pool.connection() as seed:
        await seed.execute(
            "UPDATE actors SET capacity = %s WHERE id = %s", (capacity, rider)
        )
        await upsert_location(seed, rider, (await get_order(seed, ready)).pickup)
        other = await another_order(seed, order_actors)

    async with (
        asyncio.timeout(5),
        pool.connection() as second,
        asyncio.TaskGroup() as group,
    ):
        async with pool.connection() as first:
            assert await process_one(first, 5000) == ready
            assert await pending(first, ready) == [(rider, timedelta(seconds=30), True)]
            task = group.create_task(process_one(second, 5000))
            # Observe actual contention before letting the first reservation commit.
            while True:
                blocked = await first.execute(
                    "SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))",
                    (second.info.backend_pid,),
                )
                if (await blocked.fetchone())[0]:
                    break
                await asyncio.sleep(0.01)
    assert task.result() == other
    async with pool.connection() as check:
        rows = await check.execute(
            "SELECT order_id FROM offers WHERE rider_id = %s", (rider,)
        )
        assert {row[0] for row in await rows.fetchall()} == (
            {ready} if capacity == 1 else {ready, other}
        )
        if capacity == 1:
            assert await process_one(check, 5000) is None


async def test_due_offer_keeps_history_and_moves_to_next_rider(ready, order_actors, db):
    near = order_actors["rider"].id
    far = order_actors["other_rider"].id
    await upsert_location(db, near, (await get_order(db, ready)).pickup)
    await upsert_location(db, far, Coordinates(lat=12.971, lng=77.59))
    await process_one(db, 5000)
    assert await pending(db, ready) == [(near, timedelta(seconds=30), True)]
    await db.execute(
        """UPDATE offers SET created_at = now() - interval '30 seconds',
               expires_at = now() WHERE order_id = %s""",
        (ready,),
    )
    await db.execute(
        "UPDATE dispatch_jobs SET due_at = now() WHERE order_id = %s", (ready,)
    )
    await process_one(db, 5000)
    assert await pending(db, ready) == [(far, timedelta(seconds=30), True)]
    rows = await db.execute(
        "SELECT rider_id FROM offers WHERE order_id = %s AND status = 'EXPIRED'",
        (ready,),
    )
    assert await rows.fetchall() == [(near,)]
