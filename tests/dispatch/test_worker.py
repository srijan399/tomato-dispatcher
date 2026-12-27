import asyncio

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

pytestmark = pytest.mark.anyio


async def job(conn, order_id):
    cursor = await conn.execute(
        """SELECT attempts, due_at > statement_timestamp()
           FROM dispatch_jobs WHERE order_id = %s""",
        (order_id,),
    )
    return await cursor.fetchone()


async def test_empty_and_future_jobs(ready, db):
    await db.execute(
        "UPDATE dispatch_jobs SET due_at = statement_timestamp() + interval '1 hour' "
        "WHERE order_id = %s",
        (ready,),
    )
    assert await process_one(db, 5000) is None
    assert await job(db, ready) == (0, True)
    await db.execute("DELETE FROM dispatch_jobs WHERE order_id = %s", (ready,))
    assert await process_one(db, 5000) is None


@pytest.mark.parametrize("with_rider", [False, True])
async def test_ready_job_schedules_next_check_without_assigning(
    ready, order_actors, db, with_rider
):
    order = await get_order(db, ready)
    if with_rider:
        await upsert_location(db, order_actors["rider"].id, order.pickup)
    assert await process_one(db, 5000) == ready
    assert await job(db, ready) == (1, True)
    assert await process_one(db, 5000) is None
    assert await get_order(db, ready) == order
    assigned = await db.execute(
        "SELECT 1 FROM assignments WHERE order_id = %s", (ready,)
    )
    assert await assigned.fetchone() is None
    await db.execute(
        "UPDATE dispatch_jobs SET due_at = statement_timestamp() WHERE order_id = %s",
        (ready,),
    )
    assert await process_one(db, 5000) == ready
    assert await job(db, ready) == (1 if with_rider else 2, True)


async def test_workers_skip_locked_job_and_make_progress(ready, app, order_actors):
    pool = app.state.pool
    async with pool.connection() as conn:
        # A second queue entry committed after the first.
        order = await insert_order(
            conn,
            order_actors["customer"].id,
            NewOrder(
                restaurant_id=order_actors["restaurant"].id,
                total=850,
                dropoff={"lat": 12.92, "lng": 77.60},
            ),
        )
        await record_status(conn, order.id, OrderStatus.READY, order.restaurant_id)

    async with pool.connection() as first, pool.connection() as second:
        assert await process_one(first, 5000) == ready
        # The first transaction has yet to commit. The second must not wait.
        async with asyncio.timeout(2):
            assert await process_one(second, 5000) == order.id
            assert await process_one(second, 5000) is None
    async with pool.connection() as observer:
        assert (await job(observer, ready))[0] == 1
        assert (await job(observer, order.id))[0] == 1


async def test_order_locked_by_cancellation_is_skipped(ready, db, app):
    await db.execute("SELECT id FROM orders WHERE id = %s FOR UPDATE", (ready,))
    async with asyncio.timeout(2), app.state.pool.connection() as worker:
        assert await process_one(worker, 5000) is None
    assert await job(db, ready) == (0, False)


async def test_disconnect_before_commit_keeps_job_due(ready, app, order_actors):
    pool = app.state.pool
    async with pool.connection() as seed:
        await upsert_location(
            seed, order_actors["rider"].id, (await get_order(seed, ready)).pickup
        )
    lost = await pool.getconn()
    try:
        assert await process_one(lost, 5000) == ready
        assert await job(lost, ready) == (1, True)
    finally:
        # Lose the database session with its transaction still open.
        await lost.close()
        await pool.putconn(lost)

    async with pool.connection() as replacement:
        assert await job(replacement, ready) == (0, False)
        rows = await replacement.execute(
            "SELECT id FROM offers WHERE order_id = %s", (ready,)
        )
        assert await rows.fetchall() == []
        assert await process_one(replacement, 5000) == ready
    async with pool.connection() as observer:
        assert await job(observer, ready) == (1, True)


@pytest.mark.parametrize("status", ["CANCELLED", "PICKED_UP", "DELIVERED"])
async def test_stale_job_removed_once(ready, db, status):
    await db.execute("UPDATE orders SET status = %s WHERE id = %s", (status, ready))
    assert await process_one(db, 5000) == ready
    assert await job(db, ready) is None
    assert await process_one(db, 5000) is None
    assert (await get_order(db, ready)).status == status


async def test_already_assigned_job_is_complete(assigned, db):
    assert await process_one(db, 5000) == assigned
    assert await job(db, assigned) is None
    assert await process_one(db, 5000) is None
    rows = await db.execute(
        "SELECT released_at FROM assignments WHERE order_id = %s", (assigned,)
    )
    assert await rows.fetchall() == [(None,)]


async def test_cancellation_takes_job_lock_before_order(ready, app, change, db):
    async with asyncio.timeout(5), asyncio.TaskGroup() as group:
        async with app.state.pool.connection() as conn:
            await conn.execute(
                "SELECT order_id FROM dispatch_jobs WHERE order_id = %s FOR UPDATE",
                (ready,),
            )
            cancel = group.create_task(change("CANCELLED"))
            while True:
                blocked = await conn.execute(
                    """SELECT 1 FROM pg_locks WHERE NOT granted
                       AND transactionid = pg_current_xact_id()::xid"""
                )
                if await blocked.fetchone():
                    break
                await asyncio.sleep(0.01)
            # Cancellation is waiting for the job and cannot already own the order.
            await conn.execute(
                "SELECT id FROM orders WHERE id = %s FOR UPDATE NOWAIT", (ready,)
            )
    assert cancel.result().status_code == 200
    assert await job(db, ready) is None
    assert await process_one(db, 5000) is None
