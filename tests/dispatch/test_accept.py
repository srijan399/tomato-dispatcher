from uuid import uuid4

import pytest

pytestmark = pytest.mark.anyio


async def test_accept_converts_last_slot(
    accept, offered, ready, app, db, client, url, auth, order_actors, change
):
    rider = order_actors["rider"].id
    async with app.state.pool.connection() as conn:
        await conn.execute("UPDATE actors SET capacity = 1 WHERE id = %s", (rider,))
    result = await accept()
    assert result.status_code == 200
    assert result.json() == {"order_id": str(ready), "offer_id": str(offered)}
    assert (await client.get(url, headers=auth("rider"))).json() == {"offers": []}
    repeated = await accept()
    assert repeated.status_code == 409
    assert repeated.json()["error"]["code"] == "OFFER_NOT_PENDING"
    rows = await db.execute(
        """SELECT f.status, o.status, a.rider_id, j.order_id,
                  a.accepted_at < f.expires_at
           FROM offers f JOIN orders o ON f.order_id = o.id
           JOIN assignments a ON a.order_id = o.id
           LEFT JOIN dispatch_jobs j ON j.order_id = o.id WHERE f.id = %s""",
        (offered,),
    )
    assert await rows.fetchall() == [("ACCEPTED", "READY", rider, None, True)]
    assert (await change("PICKED_UP", "other_rider")).status_code == 403
    assert (await change("PICKED_UP", "rider")).status_code == 200


@pytest.mark.parametrize(
    "who", [None, "customer", "restaurant", "admin", "other_rider"]
)
async def test_accept_permissions(accept, who):
    response = await accept(who)
    assert response.status_code == (403 if who else 401)
    assert response.json()["error"]["details"] == []


async def test_wrong_offer_owner(offered, order_actors, client, auth, accept):
    other = order_actors["other_rider"].id
    response = await client.post(
        f"/api/riders/{other}/offers/{offered}/accept", headers=auth("other_rider")
    )
    assert response.status_code == 403
    assert (await accept()).status_code == 200


async def test_unknown_and_invalid_offer(client, auth, url):
    for key, status in [(uuid4(), 404), ("bad", 422)]:
        result = await client.post(f"{url}/{key}/accept", headers=auth("rider"))
        assert result.status_code == status


async def test_cancelled_order_rejects_acceptance(accept, change):
    assert (await change("CANCELLED")).status_code == 200
    assert (await accept()).status_code == 409


@pytest.mark.parametrize("reason", ["capacity", "offline", "assigned", "not_ready"])
async def test_failed_conversion_keeps_reservation(
    accept,
    offered,
    ready,
    order_actors,
    reason,
    app,
    db,
    another_offer,
):
    rider = order_actors["rider"].id
    async with app.state.pool.connection() as conn:
        if reason == "capacity":
            await another_offer(conn, ready)
            await conn.execute("UPDATE actors SET capacity = 1 WHERE id = %s", (rider,))
        elif reason == "offline":
            await conn.execute(
                """UPDATE rider_locations
                   SET received_at = now() - interval '60 seconds'
                   WHERE rider_id = %s""",
                (rider,),
            )
        elif reason == "assigned":
            await conn.execute(
                "INSERT INTO assignments (order_id, rider_id) VALUES (%s, %s)",
                (ready, order_actors["other_rider"].id),
            )
        else:
            await conn.execute(
                "UPDATE orders SET status = 'PLACED' WHERE id = %s", (ready,)
            )
    assert (await accept()).status_code == 409
    rows = await db.execute(
        """SELECT f.status, a.rider_id FROM offers f
           JOIN dispatch_jobs j USING (order_id)
           LEFT JOIN assignments a USING (order_id) WHERE f.id = %s""",
        (offered,),
    )
    expected = order_actors["other_rider"].id if reason == "assigned" else None
    assert await rows.fetchall() == [("PENDING", expected)]
