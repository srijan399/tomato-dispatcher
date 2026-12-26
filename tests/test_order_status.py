import asyncio
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from backend import order_api
from backend.orders import get_order, get_status_history

pytestmark = pytest.mark.anyio


@pytest.fixture
def change(client, placed, auth):
    async def post(status, who="restaurant"):
        return await client.post(
            placed.headers["location"] + "/status",
            headers=auth(who),
            json={"status": status},
        )

    return post


@pytest.fixture
async def ready(paid, change):
    for target in ("ACCEPTED", "READY"):
        response = await change(target)
        assert response.status_code == 200
        assert response.json() == paid.json() | {"status": target}
    return UUID(paid.json()["id"])


async def test_delivery_history(ready, change, app, db, order_actors):
    rider = order_actors["rider"].id
    assert (await change("PICKED_UP", "rider")).status_code == 403
    async with app.state.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO assignments (order_id, rider_id) VALUES (%s, %s)",
            (ready, rider),
        )

    for target in ("PICKED_UP", "DELIVERED"):
        assert (await change(target, "other_rider")).status_code == 403
        response = await change(target, "rider")
        assert response.status_code == 200
        assert response.json() == {"id": str(ready), "status": target, "total": 1299}

    order = await get_order(db, ready)
    history = await get_status_history(db, ready)
    assert order.status == "DELIVERED"
    assert order.updated_at == history[-1].changed_at > order.created_at
    assert [(h.status, h.actor_id) for h in history] == [
        ("PLACED", order_actors["customer"].id),
        ("ACCEPTED", order_actors["restaurant"].id),
        ("READY", order_actors["restaurant"].id),
        ("PICKED_UP", rider),
        ("DELIVERED", rider),
    ]


async def test_released_assignment_is_inactive(ready, change, app, order_actors):
    async with app.state.pool.connection() as conn:
        await conn.execute(
            """INSERT INTO assignments (order_id, rider_id, released_at)
               VALUES (%s, %s, statement_timestamp())""",
            (ready, order_actors["rider"].id),
        )
    assert (await change("PICKED_UP", "rider")).status_code == 403


@pytest.mark.parametrize(
    "who,target,status,code",
    [
        ("restaurant", "ACCEPTED", 409, "PAYMENT_REQUIRED"),
        ("restaurant", "READY", 409, "INVALID_TRANSITION"),
        ("other_restaurant", "ACCEPTED", 403, "FORBIDDEN"),
        ("customer", "ACCEPTED", 403, "FORBIDDEN"),
        ("admin", "ACCEPTED", 403, "FORBIDDEN"),
        ("other_customer", "CANCELLED", 403, "FORBIDDEN"),
    ],
)
async def test_rejected_change(placed, db, change, who, target, status, code):
    order_id = UUID(placed.json()["id"])
    before = await get_order(db, order_id)
    response = await change(target, who)
    assert response.status_code == status
    assert response.json()["error"]["code"] == code
    assert await get_order(db, order_id) == before
    assert len(await get_status_history(db, order_id)) == 1


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"status": "PAID"},
        {"status": "ACCEPTED", "paid": True},
        {"status": "PICKED_UP", "rider_id": str(uuid4())},
    ],
)
async def test_only_status_is_accepted(client, auth, placed, body):
    response = await client.post(
        placed.headers["location"] + "/status", headers=auth("restaurant"), json=body
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_status_auth_and_lookup(client, auth):
    url = f"/api/orders/{uuid4()}/status"
    body = {"status": "ACCEPTED"}
    assert (await client.post(url, json=body)).status_code == 401
    missing = await client.post(url, headers=auth("restaurant"), json=body)
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "ORDER_NOT_FOUND"
    invalid = await client.post("/api/orders/bad/status", headers=auth(), json=body)
    assert invalid.status_code == 422


async def test_concurrent_acceptance_waits_for_payment(app, change, placed, db):
    order_id = UUID(placed.json()["id"])
    async with asyncio.timeout(10), asyncio.TaskGroup() as group:
        # Reproduce the webhook's lock and hold its payment uncommitted.
        async with app.state.pool.connection() as conn:
            await conn.execute(
                "SELECT id FROM orders WHERE id = %s FOR UPDATE", (order_id,)
            )
            await conn.execute(
                """INSERT INTO payments (event_id, order_id, amount)
                   VALUES (%s, %s, 1299)""",
                (str(uuid4()), order_id),
            )
            tasks = [group.create_task(change("ACCEPTED")) for _ in range(2)]
            while True:
                locks = await conn.execute(
                    """SELECT count(DISTINCT pid) FROM pg_locks
                       WHERE relation = 'orders'::regclass AND locktype = 'tuple'"""
                )
                if await locks.fetchone() == (2,):
                    break
                await asyncio.sleep(0.01)

    assert sorted(t.result().status_code for t in tasks) == [200, 409]
    assert [h.status for h in await get_status_history(db, order_id)] == [
        "PLACED",
        "ACCEPTED",
    ]


async def test_history_failure_rolls_back_status(app, auth, paid, db, monkeypatch):
    record = order_api.record_status

    async def missing_actor(conn, order_id, target, actor_id):
        # Force the history foreign key to fail after updating the order.
        await record(conn, order_id, target, uuid4())

    monkeypatch.setattr(order_api, "record_status", missing_actor)
    order_id = UUID(paid.json()["id"])
    before = await get_order(db, order_id)
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            paid.headers["location"] + "/status",
            headers=auth("restaurant"),
            json={"status": "ACCEPTED"},
        )
    assert response.status_code == 500
    assert await get_order(db, order_id) == before
    assert len(await get_status_history(db, order_id)) == 1


async def test_customer_can_cancel_placed_order(change, placed, db, order_actors):
    response = await change("CANCELLED", "customer")
    assert response.status_code == 200
    assert response.json() == placed.json() | {"status": "CANCELLED"}
    history = await get_status_history(db, UUID(placed.json()["id"]))
    assert history[-1].actor_id == order_actors["customer"].id
    assert history[-1].status == "CANCELLED"


async def test_status_openapi(client):
    paths = (await client.get("/openapi.json")).json()["paths"]
    operation = paths["/api/orders/{id}/status"]["post"]
    assert operation["security"] == [{"BearerAuth": []}]
    assert operation["requestBody"]["required"]
    assert {"200", "400", "401", "403", "404", "409", "422"} <= operation[
        "responses"
    ].keys()
