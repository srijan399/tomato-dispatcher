import asyncio
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from backend import order_api
from backend.actors import Actor, Role, insert_actors
from backend.auth import issue_token

pytestmark = pytest.mark.anyio
URL = "/api/orders"
KEY = "checkout-123"


@pytest.fixture
async def buyers(app):
    actors = [
        Actor(role="customer"),
        Actor(role="customer"),
        Actor(role="restaurant", lat=12.97, lng=77.59),
        Actor(role="rider", capacity=2),
        Actor(role="admin"),
    ]
    async with app.state.pool.connection() as conn:
        await insert_actors(conn, actors)
    try:
        yield actors
    finally:
        ids = [actor.id for actor in actors]
        async with app.state.pool.connection() as conn:
            await conn.execute(
                """DELETE FROM order_status_history WHERE order_id IN
                   (SELECT id FROM orders WHERE customer_id = ANY(%s))""",
                (ids,),
            )
            await conn.execute("DELETE FROM orders WHERE customer_id = ANY(%s)", (ids,))
            await conn.execute("DELETE FROM actors WHERE id = ANY(%s)", (ids,))


@pytest.fixture
def payload(buyers):
    return {
        "restaurant_id": str(buyers[2].id),
        "total": 1299,
        "dropoff": {"lat": 12.923, "lng": 77.601},
    }


@pytest.fixture
def headers(app, buyers):
    def build(actor=None, key=KEY):
        token = issue_token(actor or buyers[0], app.state.settings)
        result = {"Authorization": f"Bearer {token}"}
        if key is not None:
            result["Idempotency-Key"] = key
        return result

    return build


async def test_create_and_replay_original_result(client, app, buyers, headers, payload):
    first = await client.post(URL, headers=headers(), json=payload)
    assert first.status_code == 201
    result = first.json()
    order_id = UUID(result["id"])
    assert result == {"id": str(order_id), "status": "PLACED", "total": 1299}
    assert first.headers["location"] == f"{URL}/{order_id}"

    # Simulate a later lifecycle stage without implementing the status endpoint.
    async with app.state.pool.connection() as conn:
        await conn.execute(
            "UPDATE orders SET status = 'ACCEPTED' WHERE id = %s", (order_id,)
        )

    reordered = {
        "dropoff": {"lng": 77.601, "lat": 12.923},
        "total": 1299,
        "restaurant_id": payload["restaurant_id"].upper(),
    }
    retry = await client.post(URL, headers=headers(), json=reordered)
    assert retry.status_code == 201
    assert retry.json() == result
    assert retry.headers["location"] == first.headers["location"]
    assert retry.headers["x-request-id"] != first.headers["x-request-id"]

    async with app.state.pool.connection() as conn:
        cursor = await conn.execute(
            """SELECT o.id, o.status, h.status, h.actor_id
               FROM orders o JOIN order_status_history h ON h.order_id = o.id
               WHERE o.customer_id = %s""",
            (buyers[0].id,),
        )
        assert await cursor.fetchall() == [
            (order_id, "ACCEPTED", "PLACED", buyers[0].id)
        ]


@pytest.mark.parametrize(
    "change",
    [
        {"total": 1300},
        {"restaurant_id": str(uuid4())},
        {"dropoff": {"lat": 10, "lng": 20}},
    ],
)
async def test_changed_request_conflicts(client, headers, payload, change):
    first = await client.post(URL, headers=headers(), json=payload)
    assert first.status_code == 201
    changed = await client.post(URL, headers=headers(), json=payload | change)
    assert changed.status_code == 409
    assert changed.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"
    replay = await client.post(URL, headers=headers(), json=payload)
    assert replay.json() == first.json()


async def test_keys_are_customer_scoped(client, buyers, headers, payload):
    ids = set()
    for actor, key in [(buyers[0], KEY), (buyers[1], KEY), (buyers[0], "next")]:
        response = await client.post(URL, headers=headers(actor, key), json=payload)
        assert response.status_code == 201
        ids.add(response.json()["id"])
    assert len(ids) == 3


@pytest.mark.parametrize("key", [None, "", "   ", "x" * 256])
async def test_key_is_required(client, headers, payload, key):
    response = await client.post(URL, headers=headers(key=key), json=payload)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_duplicate_key_header(client, headers, payload):
    request_headers = [*headers().items(), ("Idempotency-Key", "another")]
    response = await client.post(URL, headers=request_headers, json=payload)
    assert response.status_code == 400


async def test_customer_only(client, buyers, headers, payload):
    anonymous = await client.post(URL, json=payload)
    assert anonymous.status_code == 401
    for actor in buyers:
        if actor.role != Role.CUSTOMER:
            response = await client.post(URL, headers=headers(actor), json=payload)
            assert response.status_code == 403


@pytest.mark.parametrize("field", ["customer_id", "status", "total"])
async def test_invalid_order_cannot_consume_key(client, headers, payload, field):
    invalid = payload | {field: 0}
    response = await client.post(URL, headers=headers(), json=invalid)
    assert response.status_code == 422
    valid = await client.post(URL, headers=headers(), json=payload)
    assert valid.status_code == 201


async def test_missing_or_wrong_restaurant(client, buyers, headers, payload):
    for actor_id in (uuid4(), buyers[0].id):
        invalid = payload | {"restaurant_id": str(actor_id)}
        response = await client.post(URL, headers=headers(), json=invalid)
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "RESTAURANT_NOT_FOUND"
    valid = await client.post(URL, headers=headers(), json=payload)
    assert valid.status_code == 201


async def test_failure_after_insert_rolls_back(
    app, buyers, headers, payload, monkeypatch
):
    insert = order_api.insert_order

    async def failed_insert(*args, **kwargs):
        await insert(*args, **kwargs)
        raise RuntimeError("simulated interruption")

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        with monkeypatch.context() as patch:
            patch.setattr(order_api, "insert_order", failed_insert)
            response = await http.post(URL, headers=headers(), json=payload)
            assert response.status_code == 500
        async with app.state.pool.connection() as conn:
            for query in (
                "SELECT 1 FROM orders WHERE customer_id = %s",
                "SELECT 1 FROM order_status_history WHERE actor_id = %s",
                "SELECT 1 FROM order_creation_keys WHERE customer_id = %s",
            ):
                cursor = await conn.execute(query, (buyers[0].id,))
                assert await cursor.fetchone() is None
        response = await http.post(URL, headers=headers(), json=payload)
        assert response.status_code == 201


async def test_openapi_order_contract(client):
    operation = (await client.get("/openapi.json")).json()["paths"][URL]["post"]
    assert operation["security"] == [{"BearerAuth": []}]
    assert any(
        p["name"] == "Idempotency-Key" and p["required"]
        for p in operation["parameters"]
    )
    assert "Location" in operation["responses"]["201"]["headers"]
    assert {"400", "401", "403", "404", "409", "422"} <= operation["responses"].keys()


async def race_checkouts(client, requests, *, waiters, abort_first=False):
    """Hold each new order open until other PostgreSQL sessions are blocked on it."""
    insert = order_api.insert_order
    contested_customers = set()

    async def contested_insert(conn, customer_id, draft):
        order = await insert(conn, customer_id, draft)
        if abort_first and customer_id in contested_customers:
            # The waiting retry now owns the key after the first writer rolled back.
            return order

        async with asyncio.timeout(5):
            while True:
                result = await conn.execute(
                    """
                    SELECT count(DISTINCT pid) FROM pg_locks
                    WHERE NOT granted AND locktype = 'transactionid'
                      AND transactionid = pg_current_xact_id()::xid
                    """
                )
                if await result.fetchone() == (waiters,):
                    break
                await asyncio.sleep(0.01)

        contested_customers.add(customer_id)
        if abort_first:
            raise RuntimeError("Simulated failure before commit")
        return order

    with patch.object(order_api, "insert_order", contested_insert):
        async with asyncio.timeout(10), asyncio.TaskGroup() as group:
            tasks = [
                group.create_task(client.post(URL, headers=headers, json=body))
                for headers, body in requests
            ]
    assert len(contested_customers) * (waiters + 1) == len(requests)
    return [task.result() for task in tasks]


async def assert_single_checkout(db, customer, response, total):
    assert response.status_code == 201
    body = response.json()
    order_id = UUID(body["id"])
    assert body == {"id": str(order_id), "status": "PLACED", "total": total}
    assert response.headers["location"] == f"{URL}/{order_id}"

    # Check independently so a duplicate without history or a key cannot hide in a join.
    orders = await db.execute(
        "SELECT id, status, total FROM orders WHERE customer_id = %s", (customer.id,)
    )
    assert await orders.fetchall() == [(order_id, "PLACED", total)]
    history = await db.execute(
        "SELECT order_id, status FROM order_status_history WHERE actor_id = %s",
        (customer.id,),
    )
    assert await history.fetchall() == [(order_id, "PLACED")]
    keys = await db.execute(
        """SELECT idempotency_key, order_id, response FROM order_creation_keys
           WHERE customer_id = %s""",
        (customer.id,),
    )
    assert await keys.fetchall() == [(KEY, order_id, body)]


async def test_concurrent_identical_retries(client, db, buyers, headers, payload):
    requests = [(headers(), payload)] * 6
    responses = await race_checkouts(client, requests, waiters=5)
    first = responses[0]
    await assert_single_checkout(db, buyers[0], first, payload["total"])
    for retry in responses[1:]:
        assert retry.status_code == 201
        assert retry.json() == first.json()
        assert retry.headers["location"] == first.headers["location"]


async def test_concurrent_different_totals(client, db, buyers, headers, payload):
    requests = [(headers(), payload), (headers(), payload | {"total": 1300})]
    responses = await race_checkouts(client, requests, waiters=1)
    assert sorted(r.status_code for r in responses) == [201, 409]
    for (_, body), response in zip(requests, responses, strict=True):
        if response.status_code == 201:
            await assert_single_checkout(db, buyers[0], response, body["total"])
        else:
            assert response.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"


async def test_concurrent_key_per_customer(client, db, buyers, headers, payload):
    requests = [(headers(customer), payload) for customer in buyers[:2]] * 2
    first, second, retry_first, retry_second = await race_checkouts(
        client, requests, waiters=1
    )
    await assert_single_checkout(db, buyers[0], first, payload["total"])
    await assert_single_checkout(db, buyers[1], second, payload["total"])
    assert first.json()["id"] != second.json()["id"]
    assert retry_first.status_code == retry_second.status_code == 201
    assert retry_first.json() == first.json()
    assert retry_second.json() == second.json()


async def test_concurrent_retry_after_rollback(app, db, buyers, headers, payload):
    requests = [(headers(), payload)] * 2
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        responses = await race_checkouts(client, requests, waiters=1, abort_first=True)
        replay = await client.post(URL, headers=headers(), json=payload)
    success, failure = sorted(responses, key=lambda r: r.status_code)
    assert failure.status_code == 500
    await assert_single_checkout(db, buyers[0], success, payload["total"])
    assert replay.status_code == 201
    assert replay.json() == success.json()
