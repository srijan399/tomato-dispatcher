import pytest

from backend.dispatch.worker import process_one
from backend.orders.store import OrderStatus, get_order, record_status

pytestmark = pytest.mark.anyio


async def release_state(conn, order_id):
    rows = await conn.execute(
        """SELECT f.status, a.released_at, j.order_id
           FROM offers f LEFT JOIN assignments a USING (order_id)
           LEFT JOIN dispatch_jobs j USING (order_id) WHERE order_id = %s""",
        (order_id,),
    )
    return await rows.fetchone()


@pytest.mark.parametrize("finish", ["cancel_pending", "cancel_assigned", "deliver"])
async def test_queued_order_takes_released_slot(
    finish,
    ready,
    accept,
    change,
    app,
    order_actors,
    another_offer,
    client,
    url,
    auth,
):
    pool = app.state.pool
    rider = order_actors["rider"].id
    pending = finish == "cancel_pending"
    if not pending:
        assert (await accept()).status_code == 200
    if finish == "deliver":
        assert (await change("PICKED_UP", "rider")).status_code == 200
        assert (await change("CANCELLED")).status_code == 409

    async with pool.connection() as conn:
        await conn.execute("UPDATE actors SET capacity = 1 WHERE id = %s", (rider,))
        second = await another_offer(conn, ready)
        assert await release_state(conn, second.id) is None
        state = await release_state(conn, ready)
        assert state == (
            ("PENDING", None, ready) if pending else ("ACCEPTED", None, None)
        )

    target, actor = (
        ("DELIVERED", "rider") if finish == "deliver" else ("CANCELLED", "restaurant")
    )
    assert (await change(target, actor)).status_code == 200
    async with pool.connection() as conn:
        released = await release_state(conn, ready)
        if pending:
            assert released == ("CANCELLED", None, None)
        else:
            assert released[0] == "ACCEPTED" and released[1] is not None
            assert released[2] is None

    assert (await change(target, actor)).status_code == 409
    async with pool.connection() as worker:
        assert await release_state(worker, ready) == released
        await worker.execute(
            "UPDATE dispatch_jobs SET due_at = now() WHERE order_id = %s", (second.id,)
        )
        assert await process_one(worker, 5000) == second.id
    headers = auth("rider")
    (offer,) = (await client.get(url, headers=headers)).json()["offers"]
    assert offer["order_id"] == str(second.id)
    result = await client.post(f"{url}/{offer['offer_id']}/accept", headers=headers)
    assert result.status_code == 200
    async with pool.connection() as conn:
        active = await conn.execute(
            """SELECT order_id FROM assignments
               WHERE rider_id = %s AND released_at IS NULL""",
            (rider,),
        )
        assert await active.fetchall() == [(second.id,)]


async def test_delivery_rollback_keeps_slot(ready, accept, change, db, order_actors):
    assert (await accept()).status_code == 200
    assert (await change("PICKED_UP", "rider")).status_code == 200
    async with db.transaction(force_rollback=True):
        await get_order(db, ready, for_update=True)
        await record_status(db, ready, OrderStatus.DELIVERED, order_actors["rider"].id)
        assert (await release_state(db, ready))[1] is not None
    assert (await get_order(db, ready)).status == "PICKED_UP"
    assert await release_state(db, ready) == ("ACCEPTED", None, None)
