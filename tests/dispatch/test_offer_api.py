import pytest

pytestmark = pytest.mark.anyio


async def test_live_offers_exact_shape_and_isolation(
    offered, ready, client, auth, url, order_actors
):
    for _ in range(2):
        response = await client.get(url, headers=auth("rider"))
        assert response.status_code == 200
        assert response.json() == {
            "offers": [{"offer_id": str(offered), "order_id": str(ready)}]
        }
        assert "link" not in response.headers
    other = f"/api/riders/{order_actors['other_rider'].id}/offers"
    assert (await client.get(other, headers=auth("other_rider"))).json() == {
        "offers": []
    }


@pytest.mark.parametrize("state", ["EXPIRED", "ACCEPTED", "CANCELLED", "elapsed"])
async def test_inactive_hidden_without_writes(
    offered, app, db, client, auth, url, state
):
    async with app.state.pool.connection() as conn:
        if state == "elapsed":
            await conn.execute(
                """UPDATE offers SET created_at = now() - interval '30 seconds',
                       expires_at = now() WHERE id = %s""",
                (offered,),
            )
        else:
            await conn.execute(
                "UPDATE offers SET status = %s WHERE id = %s", (state, offered)
            )
    assert (await client.get(url, headers=auth("rider"))).json() == {"offers": []}
    check = await db.execute("SELECT status FROM offers WHERE id = %s", (offered,))
    assert await check.fetchone() == ("PENDING" if state == "elapsed" else state,)


@pytest.mark.parametrize(
    "who", [None, "other_rider", "customer", "restaurant", "admin"]
)
async def test_list_permissions(client, auth, url, who):
    response = await client.get(url, headers=auth(who) if who else {})
    assert response.status_code == (403 if who else 401)
    assert response.json()["error"]["details"] == []


async def test_pagination(offered, ready, another_offer, app, client, auth, url):
    async with app.state.pool.connection() as conn:
        second = await another_offer(conn, ready)
    first = await client.get(url + "?limit=1", headers=auth("rider"))
    last = await client.get(first.links["next"]["url"], headers=auth("rider"))
    assert len(first.json()["offers"]) == len(last.json()["offers"]) == 1
    assert "link" not in last.headers
    assert {r.json()["offers"][0]["order_id"] for r in [first, last]} == {
        str(ready),
        str(second.id),
    }


async def test_list_validation(client, auth, url):
    response = await client.get(url + "?limit=101&cursor=bad", headers=auth("rider"))
    assert response.status_code == 422
    assert len(response.json()["error"]["details"]) == 2
    assert (
        await client.get("/api/riders/bad/offers", headers=auth("rider"))
    ).status_code == 422
