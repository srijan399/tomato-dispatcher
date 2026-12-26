from uuid import UUID, uuid4

import pytest

from backend.auth import issue_token
from backend.orders import get_order, get_status_history

pytestmark = pytest.mark.anyio


@pytest.fixture
def auth(app, order_actors):
    def headers(who="customer"):
        token = issue_token(order_actors[who], app.state.settings)
        return {"Authorization": f"Bearer {token}"}

    return headers


@pytest.fixture
async def placed(client, auth, order_actors):
    response = await client.post(
        "/api/orders",
        headers=auth() | {"Idempotency-Key": "read-test"},
        json={
            "restaurant_id": str(order_actors["restaurant"].id),
            "total": 1299,
            "dropoff": {"lat": 12.923, "lng": 77.601},
        },
    )
    assert response.status_code == 201
    return response


@pytest.mark.parametrize("who", ["customer", "restaurant", "admin"])
async def test_read_order(client, auth, placed, who):
    response = await client.get(placed.headers["location"], headers=auth(who))
    assert response.status_code == 200
    assert response.json() == {
        "id": placed.json()["id"],
        "status": "PLACED",
        "total": 1299,
    }


@pytest.mark.parametrize("who", ["other_customer", "other_restaurant", "rider"])
async def test_unrelated_actor_cannot_read_order(
    client, auth, placed, who, order_actors
):
    response = await client.get(
        placed.headers["location"],
        headers=auth(who),
        params={"customer_id": str(order_actors["customer"].id), "role": "admin"},
    )
    assert response.status_code == 403
    error = response.json()["error"]
    assert error["code"] == "FORBIDDEN"
    assert error["details"] == []
    assert placed.json()["id"] not in response.text


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer invalid"}])
async def test_read_requires_valid_bearer_token(client, placed, headers):
    response = await client.get(placed.headers["location"], headers=headers)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.json()["error"]["code"] == "UNAUTHORIZED"


async def test_unknown_order(client, auth):
    response = await client.get(f"/api/orders/{uuid4()}", headers=auth())
    assert response.status_code == 404
    assert response.json()["error"] == {
        "code": "ORDER_NOT_FOUND",
        "message": "Order not found",
        "details": [],
    }


async def test_invalid_order_id(client, auth):
    response = await client.get("/api/orders/bad-id", headers=auth())
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert error["details"][0]["field"] == "path.id"


async def test_repeated_reads_leave_order_and_history_unchanged(
    client, auth, placed, db
):
    order_id = UUID(placed.json()["id"])
    order = await get_order(db, order_id)
    history = await get_status_history(db, order_id)
    assert order is not None and len(history) == 1
    for _ in range(3):
        response = await client.get(placed.headers["location"], headers=auth())
        assert response.status_code == 200
        assert response.json() == placed.json()
    assert await get_order(db, order_id) == order
    assert await get_status_history(db, order_id) == history


async def test_read_current_state_after_lost_checkout_response(
    client, auth, placed, app
):
    # Simulate a later state without using the phase 4 transition endpoint.
    async with app.state.pool.connection() as conn:
        await conn.execute(
            "UPDATE orders SET status = 'ACCEPTED' WHERE id = %s",
            (UUID(placed.json()["id"]),),
        )

    # The caller has only its original request and never received the first response.
    replay = await client.send(placed.request)
    assert replay.status_code == 201
    assert replay.json() == placed.json()
    current = await client.get(replay.headers["location"], headers=auth())
    assert current.status_code == 200
    assert current.json() == replay.json() | {"status": "ACCEPTED"}


async def test_read_openapi_contract(client):
    paths = (await client.get("/openapi.json")).json()["paths"]
    operation = paths["/api/orders/{id}"]["get"]
    assert operation["security"] == [{"BearerAuth": []}]
    assert "requestBody" not in operation
    (param,) = operation["parameters"]
    assert param["in"] == "path" and param["name"] == "id"
    assert param["required"] and param["schema"]["format"] == "uuid"
    responses = operation["responses"]
    assert {"200", "401", "403", "404", "422"} <= responses.keys()
    assert (
        responses["200"]["content"]
        == paths["/api/orders"]["post"]["responses"]["201"]["content"]
    )
