from secrets import token_hex

import pytest
from httpx import ASGITransport, AsyncClient

from backend.actors import Actor, insert_actors
from backend.config import Settings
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
