from uuid import UUID

import pytest

from backend.orders.store import get_order, get_status_history

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize(
    "start,who",
    [
        ("PLACED", "customer"),
        ("PLACED", "restaurant"),
        ("PLACED", "admin"),
        ("ACCEPTED", "restaurant"),
        ("ACCEPTED", "admin"),
        ("READY", "restaurant"),
        ("READY", "admin"),
    ],
)
async def test_cancel_once_preserves_payment(
    start, who, paid, change, db, order_actors
):
    order_id = UUID(paid.json()["id"])
    payment = "SELECT * FROM payments WHERE order_id = %s"
    before = await (await db.execute(payment, (order_id,))).fetchone()
    assert before is not None
    if start != "PLACED":
        assert (await change("ACCEPTED")).status_code == 200
    if start == "READY":
        assert (await change("READY")).status_code == 200
    if start != "PLACED":
        assert (await change("CANCELLED", "customer")).status_code == 403

    response = await change("CANCELLED", who)
    assert response.status_code == 200
    assert response.json() == paid.json() | {"status": "CANCELLED"}
    for target in ("CANCELLED", "ACCEPTED"):
        rejected = await change(target, who)
        assert rejected.status_code == 409
        assert rejected.json()["error"]["code"] == "INVALID_TRANSITION"

    history = await get_status_history(db, order_id)
    assert [h.status for h in history[-2:]] == [start, "CANCELLED"]
    assert history[-1].actor_id == order_actors[who].id
    assert (await get_order(db, order_id)).status == "CANCELLED"
    assert await (await db.execute(payment, (order_id,))).fetchone() == before


async def test_cancel_releases_assignment_once(assigned, change, db):
    query = "SELECT released_at FROM assignments WHERE order_id = %s"
    assert (await change("CANCELLED", "other_restaurant")).status_code == 403
    assert await (await db.execute(query, (assigned,))).fetchone() == (None,)
    assert (await change("CANCELLED")).status_code == 200
    released = await (await db.execute(query, (assigned,))).fetchone()
    assert released[0] is not None
    assert (await change("CANCELLED", "admin")).status_code == 409
    assert (await change("PICKED_UP", "rider")).status_code == 403
    assert await (await db.execute(query, (assigned,))).fetchone() == released


async def test_no_cancellation_after_pickup(assigned, change, db):
    for target in ("PICKED_UP", "DELIVERED"):
        assert (await change(target, "rider")).status_code == 200
        for who in ("restaurant", "admin", "customer"):
            assert (await change("CANCELLED", who)).status_code == 409
        assert (await get_order(db, assigned)).status == target
    assert len(await get_status_history(db, assigned)) == 5
