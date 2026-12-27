import asyncio
import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from time import time
from uuid import uuid4

import pytest
from pydantic import SecretStr

from backend.orders.store import NewOrder, insert_order

pytestmark = pytest.mark.anyio
URL = "/api/payments/webhook"
SECRET = "fixture-provider-key"


@pytest.fixture(autouse=True)
def provider(monkeypatch):
    monkeypatch.setenv("TOMATO_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("TOMATO_WEBHOOK_TOLERANCE_SECONDS", "60")


async def place(app, actors):
    draft = NewOrder(
        restaurant_id=actors["restaurant"].id,
        total=1299,
        dropoff={"lat": 12.92, "lng": 77.60},
    )
    async with app.state.pool.connection() as conn:
        return await insert_order(conn, actors["customer"].id, draft)


@pytest.fixture
async def event(app, order_actors):
    order = await place(app, order_actors)
    return {
        "id": str(uuid4()),
        "type": "payment.succeeded",
        "data": {"order_id": str(order.id), "amount": order.total},
    }


def signed(event, offset=0, secret=SECRET):
    raw = json.dumps(event, indent=2).encode()
    t = int(time()) + offset
    mac = hmac.new(secret.encode(), f"{t}.".encode() + raw, hashlib.sha256)
    headers = {
        "Content-Type": "application/json",
        "X-Signature": f"t={t},v1={mac.hexdigest()}",
    }
    return {"content": raw, "headers": headers}


async def test_payment_and_replays(client, db, event):
    request = signed(event)
    response = await client.post(URL, **request)
    assert response.status_code == 200
    assert response.json() == {"received": True}
    for retry in (request, signed(event, -5), signed(event | {"id": str(uuid4())})):
        duplicate = await client.post(URL, **retry)
        assert duplicate.status_code == 409
        assert duplicate.json()["error"]["code"] == "PAYMENT_CONFLICT"

    rows = await db.execute(
        """SELECT p.event_id, p.amount, o.status FROM payments p
           JOIN orders o ON o.id = p.order_id WHERE o.id = %s""",
        (event["data"]["order_id"],),
    )
    assert await rows.fetchall() == [(event["id"], 1299, "PLACED")]


async def test_event_cannot_pay_another_order(client, event, app, order_actors):
    other = await place(app, order_actors)
    assert (await client.post(URL, **signed(event))).status_code == 200
    event["data"]["order_id"] = str(other.id)
    assert (await client.post(URL, **signed(event))).status_code == 409
    event["id"] = str(uuid4())
    assert (await client.post(URL, **signed(event))).status_code == 200


@pytest.mark.parametrize(
    "case", ["missing", "duplicate", "tampered", "wrong", "old", "future"]
)
async def test_unauthenticated_event(client, event, case):
    request = signed(event)
    if case == "missing":
        del request["headers"]["X-Signature"]
    elif case == "duplicate":
        headers = request["headers"]
        request["headers"] = [*headers.items(), ("X-Signature", headers["X-Signature"])]
    elif case == "tampered":
        request["content"] += b" "
    elif case == "wrong":
        request = signed(event, secret="another-provider")
    else:
        request = signed(event, -120 if case == "old" else 120)
    response = await client.post(URL, **request)
    assert response.status_code == 401
    assert response.json()["error"]["details"] == []
    assert (await client.post(URL, **signed(event))).status_code == 200


@pytest.mark.parametrize(
    "change, status",
    [
        ({"type": "payment.failed"}, 422),
        ({"id": " "}, 422),
        ({"amount": "1299"}, 422),
        ({"amount": True}, 422),
        ({"amount": 1298}, 409),
        ({"amount": 1300}, 409),
        ({"order_id": str(uuid4())}, 404),
        ({"order_id": "bad-id"}, 422),
    ],
)
async def test_invalid_event_does_not_consume_key(client, event, change, status):
    if "amount" in change or "order_id" in change:
        change = {"data": event["data"] | change}
    response = await client.post(URL, **signed(event | change))
    assert response.status_code == status
    assert response.json()["error"]["code"]
    assert (await client.post(URL, **signed(event))).status_code == 200


async def test_cancelled_order(client, app, event):
    async with app.state.pool.connection() as conn:
        await conn.execute(
            "UPDATE orders SET status = 'CANCELLED' WHERE id = %s",
            (event["data"]["order_id"],),
        )
    response = await client.post(URL, **signed(event))
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "ORDER_NOT_PAYABLE"


@pytest.mark.parametrize("same_id", [True, False])
async def test_concurrent_delivery(client, event, db, same_id):
    other = event if same_id else event | {"id": str(uuid4())}
    async with asyncio.timeout(10), asyncio.TaskGroup() as group:
        # Release the row only after both deliveries are trying to lock it.
        async with db.transaction(force_rollback=True):
            await db.execute(
                "SELECT id FROM orders WHERE id = %s FOR UPDATE",
                (event["data"]["order_id"],),
            )
            tasks = [
                group.create_task(client.post(URL, **signed(body)))
                for body in (event, other)
            ]
            while True:
                locks = await db.execute(
                    """SELECT count(DISTINCT pid) FROM pg_locks
                       WHERE relation = 'orders'::regclass AND locktype = 'tuple'"""
                )
                if await locks.fetchone() == (2,):
                    break
                await asyncio.sleep(0.01)
    assert sorted(t.result().status_code for t in tasks) == [200, 409]
    rows = await db.execute(
        "SELECT count(*) FROM payments WHERE order_id = %s",
        (event["data"]["order_id"],),
    )
    assert await rows.fetchone() == (1,)


async def test_unconfigured_provider(client, app, event, monkeypatch):
    monkeypatch.setattr(app.state.settings, "webhook_secret", SecretStr(""))
    assert (await client.post(URL, **signed(event))).status_code == 503


async def test_malformed_json(client):
    response = await client.post(
        URL, content=b"{", headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "MALFORMED_JSON"


async def test_webhook_docs(client):
    schema = (await client.get("/openapi.json")).json()
    operation = schema["paths"][URL]["post"]
    assert operation["security"] == [{"WebhookSignature": []}]
    assert "application/json" in operation["requestBody"]["content"]
    assert {"200", "400", "401", "404", "409", "422", "503"} <= operation[
        "responses"
    ].keys()


async def test_grading_key_only_works_inside_window(app, client, event, monkeypatch):
    settings = app.state.settings
    grading_key = "public-fixture"
    settings.eval_webhook_secret = SecretStr(grading_key)
    request = signed(event, secret=grading_key)
    deadline = datetime.now(UTC) + timedelta(minutes=5)
    settings.eval_until = deadline
    settings.eval_enabled = False
    assert (await client.post(URL, **request)).status_code == 401
    settings.eval_enabled = True
    assert (await client.post(URL, **signed(event))).status_code == 401
    assert (await client.post(URL, **request)).status_code == 200
    assert (await client.post(URL, **request)).status_code == 409
    monkeypatch.setattr("backend.core.config.time", deadline.timestamp)
    assert (await client.post(URL, **request)).status_code == 401
    # The restored normal signing key authenticates, then hits replay detection.
    assert (await client.post(URL, **signed(event))).status_code == 409
