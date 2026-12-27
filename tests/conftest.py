import asyncio
from secrets import token_hex
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from backend.auth.actors import Actor, insert_actors
from backend.auth.security import issue_token
from backend.core.config import Settings
from backend.main import create_app


@pytest.fixture(autouse=True)
def signing_key(monkeypatch):
    monkeypatch.setenv("TOMATO_JWT_SECRET", token_hex(32))


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def app():
    settings = Settings(
        db_host="127.0.0.1",
        db_name="tomato_test",
        db_user="tomato",
        db_sslmode="disable",
    )
    settings.db_port = settings.test_db_port
    application = create_app(settings)
    async with application.router.lifespan_context(application):
        pool = application.state.pool
        async with pool.connection() as conn:
            cursor = await conn.execute("SELECT current_database(), current_user")
            if await cursor.fetchone() != ("tomato_test", "tomato"):
                pytest.fail("Expected the local tomato_test database and tomato role")
        yield application
    assert pool.closed


@pytest.fixture
async def client(app):
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as http:
        yield http


@pytest.fixture
async def db(app):
    async with app.state.pool.connection() as conn:
        async with conn.transaction(force_rollback=True):
            yield conn


@pytest.fixture
async def order_actors(app):
    actors = {
        "customer": Actor(role="customer"),
        "other_customer": Actor(role="customer"),
        "restaurant": Actor(role="restaurant", lat=12.97, lng=77.59),
        "other_restaurant": Actor(role="restaurant", lat=13.0, lng=77.6),
        "rider": Actor(role="rider", capacity=2),
        "other_rider": Actor(role="rider", capacity=2),
        "admin": Actor(role="admin"),
    }
    async with app.state.pool.connection() as conn:
        await insert_actors(conn, list(actors.values()))
    try:
        yield actors
    finally:
        ids = [actor.id for actor in actors.values()]
        async with app.state.pool.connection() as conn:
            await conn.execute(
                """DELETE FROM order_status_history WHERE order_id IN
                   (SELECT id FROM orders WHERE customer_id = ANY(%s))""",
                (ids,),
            )
            await conn.execute(
                """DELETE FROM payments WHERE order_id IN
                   (SELECT id FROM orders WHERE customer_id = ANY(%s))""",
                (ids,),
            )
            await conn.execute("DELETE FROM orders WHERE customer_id = ANY(%s)", (ids,))
            await conn.execute("DELETE FROM actors WHERE id = ANY(%s)", (ids,))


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


@pytest.fixture
async def paid(app, placed):
    async with app.state.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO payments (event_id, order_id, amount) VALUES (%s, %s, %s)",
            (str(uuid4()), placed.json()["id"], placed.json()["total"]),
        )
    return placed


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


@pytest.fixture
async def assigned(ready, app, order_actors):
    async with app.state.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO assignments (order_id, rider_id) VALUES (%s, %s)",
            (ready, order_actors["rider"].id),
        )
    return ready


@pytest.fixture
def competing_changes(change):
    async def start(group, conn, status):
        # Keep the caller's order lock until both requests reach PostgreSQL.
        tasks = [group.create_task(change(status)) for _ in range(2)]
        while True:
            locks = await conn.execute(
                """SELECT count(DISTINCT pid) FROM pg_locks
                   WHERE relation = 'orders'::regclass AND locktype = 'tuple'"""
            )
            if await locks.fetchone() == (2,):
                return tasks
            await asyncio.sleep(0.01)

    return start
