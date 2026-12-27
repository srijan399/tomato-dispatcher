from datetime import UTC, datetime, timedelta
from uuid import UUID

import jwt
import pytest
from httpx import ASGITransport, AsyncClient

from backend.auth.actors import get_actor, insert_actors
from backend.core import rate_limit
from backend.core.config import FeatureFlags
from backend.main import create_app

pytestmark = pytest.mark.anyio
URL = "/api/eval/actors"
PAYLOAD = {
    "riders": 2,
    "restaurants": 1,
    "customers": 1,
    "near": {"lat": 12.97, "lng": 77.59},
    "rider_capacity": 2,
}


@pytest.fixture(autouse=True)
def enable_hook(monkeypatch):
    monkeypatch.setenv("TOMATO_EVAL_ENABLED", "true")


@pytest.fixture
async def create_batch(app, client):
    ids = []

    async def create(**changes):
        response = await client.post(URL, json=PAYLOAD | changes)
        if response.is_success:
            for group in response.json().values():
                ids.extend(UUID(row["id"]) for row in group)
        return response

    yield create
    if ids:
        async with app.state.pool.connection() as conn:
            await conn.execute("DELETE FROM actors WHERE id = ANY(%s)", (ids,))


async def test_disabled_hook_has_no_route(monkeypatch):
    monkeypatch.setenv("TOMATO_EVAL_ENABLED", "false")
    monkeypatch.setenv("TOMATO_DB_PASSWORD", "placeholder")
    app = create_app()
    assert URL not in app.openapi()["paths"]
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        for body in (PAYLOAD, {}):
            response = await c.post(URL, json=body)
            assert response.status_code == 404


async def test_actor_batch_charged_once_per_request(create_batch, monkeypatch):
    monkeypatch.setattr(rate_limit, "monotonic", lambda: 10)
    monkeypatch.setitem(rate_limit.LIMITS, "evaluation", 1)
    first = await create_batch()
    assert first.status_code == 201
    assert first.headers["RateLimit-Remaining"] == "0"
    assert (await create_batch()).status_code == 429


async def test_exact_contract_and_usable_tokens(app, client, create_batch, caplog):
    response = await create_batch()
    assert response.status_code == 201
    assert response.headers["cache-control"] == "no-store"
    data = response.json()
    assert set(data) == {"riders", "restaurants", "customers"}
    assert URL in app.openapi()["paths"]
    ids = set()
    for group, role in [
        ("riders", "rider"),
        ("restaurants", "restaurant"),
        ("customers", "customer"),
    ]:
        assert len(data[group]) == PAYLOAD[group]
        for item in data[group]:
            expected = {"id", "token"}
            if group == "riders":
                expected.add("capacity")
                assert item["capacity"] == 2
            assert set(item) == expected
            actor_id = UUID(item["id"])
            ids.add(actor_id)
            token = item["token"]
            auth = {"Authorization": f"Bearer {token}"}
            me = await client.get("/api/actors/me", headers=auth)
            assert me.status_code == 200
            assert me.json() == {"id": str(actor_id), "role": role}
            assert token not in caplog.text
            async with app.state.pool.connection() as conn:
                actor = await get_actor(conn, actor_id)
            assert actor.role == role
            if group == "restaurants":
                assert (actor.lat, actor.lng) == (12.97, 77.59)
            if group == "riders":
                assert actor.capacity == 2
    assert len(ids) == 4


async def test_empty_groups_and_capacity(create_batch):
    response = await create_batch(
        riders=1, restaurants=0, customers=0, rider_capacity=3
    )
    data = response.json()
    assert data["customers"] == data["restaurants"] == []
    assert data["riders"][0]["capacity"] == 3


@pytest.mark.parametrize(
    "change",
    [
        {"admins": 1},
        {"role": "admin"},
        {"rider_capacity": 0},
        {"rider_capacity": True},
        {"riders": -1},
        {"riders": False},
        {"customers": 1001},
        {"restaurants": 1.2},
        {"near": {"lat": 91, "lng": 0}},
        {"near": {"lat": 0, "lng": -181}},
        {"near": {"lat": 0, "lng": 0, "admin": True}},
    ],
)
async def test_invalid_batch_writes_nothing(app, create_batch, change):
    async with app.state.pool.connection() as conn:
        before = await (await conn.execute("SELECT count(*) FROM actors")).fetchone()
        response = await create_batch(**change)
        after = await (await conn.execute("SELECT count(*) FROM actors")).fetchone()
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert after == before


async def test_evaluator_sized_batch(create_batch):
    response = await create_batch(riders=100, restaurants=10, customers=300)
    assert response.status_code == 201
    assert {k: len(v) for k, v in response.json().items()} == {
        "riders": 100,
        "restaurants": 10,
        "customers": 300,
    }


def test_hook_is_opt_in(monkeypatch):
    monkeypatch.delenv("TOMATO_EVAL_ENABLED")
    assert not FeatureFlags(_env_file=None).eval_enabled


async def test_failed_batch_rolls_back_every_actor(app, monkeypatch):
    attempted = []

    async def duplicate_last(conn, actors):
        attempted.extend(actor.id for actor in actors)
        await insert_actors(conn, [*actors, actors[-1]])

    monkeypatch.setattr("backend.evaluation.api.insert_actors", duplicate_last)
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        response = await http.post(URL, json=PAYLOAD)
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "INTERNAL_SERVER_ERROR"
    assert len(attempted) == 4
    async with app.state.pool.connection() as conn:
        cursor = await conn.execute(
            "SELECT count(*) FROM actors WHERE id = ANY(%s)", (attempted,)
        )
        assert await cursor.fetchone() == (0,)


async def test_grading_deadline_is_enforced_without_restart(
    app, client, create_batch, monkeypatch
):
    settings = app.state.settings
    deadline = datetime.now(UTC).replace(microsecond=0) + timedelta(minutes=5)
    settings.eval_until = deadline
    batch = await create_batch()
    assert batch.status_code == 201
    for actors in batch.json().values():
        for actor in actors:
            token = jwt.decode(
                actor["token"],
                settings.jwt_secret.get_secret_value(),
                algorithms=["HS256"],
                audience="tomato-api",
            )
            assert token["exp"] == int(deadline.timestamp())

    monkeypatch.setattr("backend.core.config.time", deadline.timestamp)
    assert (await client.post(URL, json=PAYLOAD)).status_code == 404
    assert URL not in create_app(settings).openapi()["paths"]


async def test_deadline_does_not_override_disabled_flag(monkeypatch):
    monkeypatch.setenv("TOMATO_EVAL_ENABLED", "false")
    monkeypatch.setenv(
        "TOMATO_EVAL_UNTIL", (datetime.now(UTC) + timedelta(days=1)).isoformat()
    )
    assert URL not in create_app().openapi()["paths"]
