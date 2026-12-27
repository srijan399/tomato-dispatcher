import asyncio

import pytest

from backend.dispatch.worker import process_one
from backend.locations.coordinates import Coordinates
from backend.locations.store import upsert_location

pytestmark = pytest.mark.anyio


async def waiter(conn, blocking_pid):
    """Return only after a second PostgreSQL backend is actually blocked."""
    while True:
        rows = await conn.execute(
            """SELECT pid FROM pg_locks WHERE NOT granted
               AND %s = ANY(pg_blocking_pids(pid))""",
            (blocking_pid,),
        )
        if row := await rows.fetchone():
            return row[0]
        await asyncio.sleep(0.01)


async def lock_rider(conn, rider):
    await conn.execute(
        "SELECT id FROM actors WHERE id = %s FOR NO KEY UPDATE", (rider,)
    )


async def occupancy(conn, rider):
    rows = await conn.execute(
        """SELECT
            (SELECT count(*) FROM assignments
             WHERE rider_id = %s AND released_at IS NULL),
            (SELECT count(*) FROM offers WHERE rider_id = %s
             AND status = 'PENDING' AND expires_at > clock_timestamp())""",
        (rider, rider),
    )
    return await rows.fetchone()


async def accept_only_offer(client, headers, url, order_id):
    (offer,) = (await client.get(url, headers=headers)).json()["offers"]
    assert offer["order_id"] == str(order_id)
    result = await client.post(f"{url}/{offer['offer_id']}/accept", headers=headers)
    assert result.status_code == 200


@pytest.mark.parametrize("jobs", [1, 2])
async def test_two_workers_last_slot(
    jobs,
    app,
    accept,
    ready,
    order_actors,
    queue_order,
    auth,
    client,
    url,
):
    pool = app.state.pool
    rider = order_actors["rider"].id
    assert (await accept()).status_code == 200
    async with pool.connection() as seed:
        queued = [(await queue_order(seed, ready)).id for _ in range(jobs)]
        assert await occupancy(seed, rider) == (1, 0)

    async def work():
        async with pool.connection() as conn:
            order_id = await process_one(conn, 5000)
            return order_id, await occupancy(conn, rider)

    async with asyncio.timeout(5), asyncio.TaskGroup() as group:
        async with pool.connection() as gate:
            await lock_rider(gate, rider)
            first = group.create_task(work())
            pid = await waiter(gate, gate.info.backend_pid)
            second = group.create_task(work())
            if jobs == 1:
                # The only job is locked. SKIP LOCKED must allow immediate progress.
                assert await second == (None, (1, 0))
            else:
                # Both workers passed the initial capacity query before either wrote.
                await waiter(gate, pid)

    assert first.result() == (queued[0], (1, 1))
    if jobs == 2:
        assert second.result() == (queued[1], (1, 1))

    await accept_only_offer(client, auth("rider"), url, queued[0])
    async with pool.connection() as check:
        assert await occupancy(check, rider) == (2, 0)
        rows = await check.execute(
            "SELECT order_id FROM dispatch_jobs WHERE order_id = ANY(%s)", (queued,)
        )
        assert await rows.fetchall() == [(order,) for order in queued[1:]]


@pytest.mark.parametrize(
    "first,second",
    [
        ("accept", "accept"),
        ("cancel", "accept"),
        ("accept", "cancel"),
    ],
)
async def test_competing_requests(
    first, second, app, order_actors, accept, change, ready, db
):
    rider = order_actors["rider"].id

    async def request(action):
        return await accept() if action == "accept" else await change("CANCELLED")

    async with asyncio.timeout(5), asyncio.TaskGroup() as group:
        async with app.state.pool.connection() as gate:
            await lock_rider(gate, rider)
            winner = group.create_task(request(first))
            pid = await waiter(gate, gate.info.backend_pid)
            follower = group.create_task(request(second))
            await waiter(gate, pid)

    assert winner.result().status_code == 200
    assert follower.result().status_code == (409 if second == "accept" else 200)
    state = await db.execute(
        """SELECT o.status, f.status, a.rider_id, a.released_at IS NOT NULL, j.order_id
           FROM offers f JOIN orders o ON o.id = f.order_id
           LEFT JOIN assignments a ON a.order_id = o.id
           LEFT JOIN dispatch_jobs j ON j.order_id = o.id WHERE o.id = %s""",
        (ready,),
    )
    cancelled = "cancel" in (first, second)
    expected = (
        "CANCELLED" if cancelled else "READY",
        "ACCEPTED" if first == "accept" else "CANCELLED",
        rider if first == "accept" else None,
        second == "cancel",
        None,
    )
    assert await state.fetchall() == [expected]
    assert await occupancy(db, rider) == ((0, 0) if cancelled else (1, 0))


async def test_timeout_worker_blocks_late_accept(
    app,
    ready,
    offered,
    accept,
    order_actors,
    db,
    client,
    auth,
):
    other = order_actors["other_rider"].id
    async with asyncio.timeout(5), asyncio.TaskGroup() as group:
        async with app.state.pool.connection() as worker:
            await upsert_location(worker, other, Coordinates(lat=12.971, lng=77.59))
            await worker.execute(
                """UPDATE offers SET created_at = now() - interval '30 seconds',
                       expires_at = now() WHERE id = %s""",
                (offered,),
            )
            await worker.execute(
                "UPDATE dispatch_jobs SET due_at = now() WHERE order_id = %s", (ready,)
            )
            assert await process_one(worker, 5000) == ready
            # The old offer still appears pending to the HTTP transaction.
            late = group.create_task(accept())
            await waiter(worker, worker.info.backend_pid)
    assert late.result().status_code == 409
    assert late.result().json()["error"]["code"] == "OFFER_EXPIRED"
    url = f"/api/riders/{other}/offers"
    await accept_only_offer(client, auth("other_rider"), url, ready)
    rows = await db.execute(
        "SELECT rider_id FROM assignments WHERE order_id = %s", (ready,)
    )
    assert await rows.fetchall() == [(other,)]


async def test_expired_slot_used_while_old_accept_waits(
    ready,
    offered,
    accept,
    app,
    order_actors,
    queue_order,
    db,
    client,
    auth,
    url,
):
    pool = app.state.pool
    rider = order_actors["rider"].id
    async with pool.connection() as seed:
        await seed.execute("UPDATE actors SET capacity = 1 WHERE id = %s", (rider,))
        second = await queue_order(seed, ready)
        # The second job was queued before the original reservation expired.
        await seed.execute(
            """UPDATE offers
               SET created_at = statement_timestamp() - interval '30 seconds',
                   expires_at = statement_timestamp() WHERE id = %s""",
            (offered,),
        )
        await seed.execute(
            """UPDATE dispatch_jobs SET due_at = statement_timestamp()
               WHERE order_id = %s""",
            (ready,),
        )
    async with asyncio.timeout(5), asyncio.TaskGroup() as group:
        async with pool.connection() as worker:
            assert await process_one(worker, 5000) == second.id
            assert await occupancy(worker, rider) == (0, 1)
            late = group.create_task(accept())
            await waiter(worker, worker.info.backend_pid)
    assert late.result().status_code == 409
    assert late.result().json()["error"]["code"] == "OFFER_EXPIRED"
    await accept_only_offer(client, auth("rider"), url, second.id)
    assert await occupancy(db, rider) == (1, 0)
    assert await process_one(db, 5000) == ready
    assert await occupancy(db, rider) == (1, 0)
