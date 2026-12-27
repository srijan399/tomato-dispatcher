import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from backend.dispatch.offers import is_live
from backend.dispatch.worker import process_one
from backend.locations.coordinates import Coordinates
from backend.locations.store import upsert_location

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize("offset, live", [(-1, True), (0, False), (1, False)])
def test_thirty_second_boundary(offset, live):
    created = datetime(2026, 1, 1, tzinfo=UTC)
    deadline = created + timedelta(seconds=30)
    assert is_live(deadline, deadline + timedelta(microseconds=offset)) is live


async def set_deadline(conn, offer_id, seconds):
    await conn.execute(
        """WITH changed AS (
               UPDATE offers
               SET expires_at = statement_timestamp() + %s * interval '1 second',
                   created_at = statement_timestamp() + %s * interval '1 second'
               WHERE id = %s RETURNING order_id, expires_at
           )
           UPDATE dispatch_jobs j SET due_at = changed.expires_at
           FROM changed WHERE j.order_id = changed.order_id""",
        (seconds, seconds - 30, offer_id),
    )


async def test_late_accept_before_and_after_worker(
    offered,
    accept,
    app,
    order_actors,
    ready,
    auth,
    client,
):
    pool = app.state.pool
    other = order_actors["other_rider"].id
    async with pool.connection() as conn:
        await set_deadline(conn, offered, -1)
        await upsert_location(conn, other, Coordinates(lat=12.971, lng=77.59))

    # Nothing is running the worker yet. The API still enforces the cutoff.
    late = await accept()
    assert late.status_code == 409
    assert late.json()["error"]["code"] == "OFFER_EXPIRED"
    async with pool.connection() as conn:
        state = await conn.execute(
            "SELECT status FROM offers WHERE id = %s", (offered,)
        )
        assert await state.fetchone() == ("PENDING",)
        assert await process_one(conn, 5000) == ready
    retry = await accept()
    assert retry.status_code == 409
    assert retry.json() == late.json()

    url = f"/api/riders/{other}/offers"
    headers = auth("other_rider")
    (replacement,) = (await client.get(url, headers=headers)).json()["offers"]
    assert replacement["order_id"] == str(ready)
    assert replacement["offer_id"] != str(offered)
    new_url = f"{url}/{replacement['offer_id']}/accept"
    assert (await client.post(new_url, headers=headers)).status_code == 200


async def test_no_replacement_reschedules(ready, offered, db):
    await set_deadline(db, offered, 0)
    assert await process_one(db, 5000) == ready
    assert await process_one(db, 5000) is None
    rows = await db.execute(
        """SELECT status, attempts, due_at > statement_timestamp()
           FROM offers JOIN dispatch_jobs USING (order_id) WHERE order_id = %s""",
        (ready,),
    )
    assert await rows.fetchall() == [("EXPIRED", 2, True)]


async def test_wait_for_rider_lock_crosses_deadline(offered, accept, app, order_actors):
    pool = app.state.pool
    async with pool.connection() as conn:
        await set_deadline(conn, offered, 1)
    async with asyncio.timeout(5), asyncio.TaskGroup() as group:
        async with pool.connection() as blocker:
            await blocker.execute(
                "SELECT id FROM actors WHERE id = %s FOR NO KEY UPDATE",
                (order_actors["rider"].id,),
            )
            task = group.create_task(accept())
            while True:
                waiting = await blocker.execute(
                    """SELECT 1 FROM pg_locks WHERE NOT granted
                       AND transactionid = pg_current_xact_id()::xid"""
                )
                if await waiting.fetchone():
                    break
                await asyncio.sleep(0.01)
            time_left = await blocker.execute(
                "SELECT expires_at - clock_timestamp() FROM offers WHERE id = %s",
                (offered,),
            )
            seconds = (await time_left.fetchone())[0].total_seconds()
            assert seconds > 0
            await asyncio.sleep(seconds + 0.02)
    assert task.result().status_code == 409
    assert task.result().json()["error"]["code"] == "OFFER_EXPIRED"
