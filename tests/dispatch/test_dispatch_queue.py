import asyncio
from uuid import UUID

import pytest
from httpx import ASGITransport, AsyncClient

from backend.orders import api as order_api
from backend.orders.store import get_order, get_status_history

pytestmark = pytest.mark.anyio


async def jobs(conn, order_id):
    result = await conn.execute(
        "SELECT due_at, attempts FROM dispatch_jobs WHERE order_id = %s", (order_id,)
    )
    return await result.fetchall()


async def test_concurrent_ready_enqueues_once(paid, change, db, competing_changes):
    order_id = UUID(paid.json()["id"])
    assert (await change("ACCEPTED")).status_code == 200
    assert await jobs(db, order_id) == []

    async with asyncio.timeout(10), asyncio.TaskGroup() as group:
        async with db.transaction(force_rollback=True):
            await db.execute(
                "SELECT id FROM orders WHERE id = %s FOR UPDATE", (order_id,)
            )
            tasks = await competing_changes(group, db, "READY")

    assert sorted(task.result().status_code for task in tasks) == [200, 409]
    queued = await jobs(db, order_id)
    assert len(queued) == 1
    due_at, attempts = queued[0]
    now = await db.execute("SELECT statement_timestamp()")
    assert due_at <= (await now.fetchone())[0]
    assert attempts == 0
    assert (await change("READY")).status_code == 409
    assert await jobs(db, order_id) == queued
    assert [h.status for h in await get_status_history(db, order_id)] == [
        "PLACED",
        "ACCEPTED",
        "READY",
    ]
    riders = await db.execute(
        "SELECT 1 FROM assignments WHERE order_id = %s", (order_id,)
    )
    assert await riders.fetchone() is None


async def test_ready_rollback_and_retry(app, auth, paid, change, db, monkeypatch):
    order_id = UUID(paid.json()["id"])
    assert (await change("ACCEPTED")).status_code == 200
    before = await get_order(db, order_id)
    history = await get_status_history(db, order_id)
    record = order_api.record_status
    pending = []

    async def interrupted(conn, *args):
        await record(conn, *args)
        pending.extend(await jobs(conn, order_id))
        raise RuntimeError("Interrupted after queue insert")

    with monkeypatch.context() as patch:
        patch.setattr(order_api, "record_status", interrupted)
        transport = ASGITransport(app=app, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post(
                paid.headers["location"] + "/status",
                headers=auth("restaurant"),
                json={"status": "READY"},
            )
    assert response.status_code == 500
    assert len(pending) == 1
    assert await get_order(db, order_id) == before
    assert await get_status_history(db, order_id) == history
    assert await jobs(db, order_id) == []
    assert (await change("READY")).status_code == 200
    assert len(await jobs(db, order_id)) == 1


async def test_cancel_removes_due_job(ready, db, change):
    queued = await jobs(db, ready)
    assert len(queued) == 1
    assert (await change("CANCELLED", "customer")).status_code == 403
    assert await jobs(db, ready) == queued
    assert (await change("CANCELLED")).status_code == 200
    assert await jobs(db, ready) == []


async def test_pickup_leaves_no_pending_work(assigned, db, change):
    assert len(await jobs(db, assigned)) == 1
    assert (await change("PICKED_UP", "rider")).status_code == 200
    assert await jobs(db, assigned) == []
