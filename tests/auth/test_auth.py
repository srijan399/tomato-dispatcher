import time
from typing import Annotated
from uuid import UUID, uuid4

import jwt
import pytest
from fastapi import Depends
from pydantic import ValidationError

from backend.auth.actors import Actor, Role, insert_actor
from backend.auth.security import issue_token, require_owner, require_roles
from backend.core.config import Settings

pytestmark = pytest.mark.anyio


@pytest.fixture
async def identities(app):
    actors = [
        Actor(role=Role.CUSTOMER),
        Actor(role=Role.RESTAURANT, lat=12.97, lng=77.59),
        Actor(role=Role.RIDER, capacity=2),
        Actor(role=Role.ADMIN),
    ]
    async with app.state.pool.connection() as conn:
        for actor in actors:
            await insert_actor(conn, actor)
    try:
        yield {actor.role: actor for actor in actors}
    finally:
        async with app.state.pool.connection() as conn:
            await conn.execute(
                "DELETE FROM actors WHERE id = ANY(%s)", ([a.id for a in actors],)
            )


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def assert_unauthorized(response):
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.json()["error"]["code"] == "UNAUTHORIZED"
    assert response.json()["error"]["details"] == []


@pytest.mark.parametrize("role", list(Role))
async def test_actor_identity(app, client, identities, role):
    actor = identities[role]
    token = issue_token(actor, app.state.settings)
    response = await client.get("/api/actors/me", headers=auth(token))
    assert response.status_code == 200
    assert response.json() == {"id": str(actor.id), "role": role.value}


@pytest.mark.parametrize("value", ["", "Basic abc", "Bearer", "Bearer invalid.token"])
async def test_invalid_credentials(client, value):
    headers = {"Authorization": value} if value else {}
    assert_unauthorized(await client.get("/api/actors/me", headers=headers))


@pytest.mark.parametrize(
    "case",
    [
        "expired",
        "missing_exp",
        "wrong_issuer",
        "wrong_audience",
        "wrong_key",
        "unknown_actor",
        "stale_role",
        "invalid_id",
        "invalid_exp",
        "future",
    ],
)
async def test_invalid_token_claims(app, client, identities, case):
    settings = app.state.settings
    key = settings.jwt_secret.get_secret_value()
    actor = identities[Role.CUSTOMER]
    token = issue_token(actor, settings)
    claims = jwt.decode(token, key, algorithms=["HS256"], audience="tomato-api")
    changes = {
        "expired": {"exp": int(time.time()) - 1},
        "wrong_issuer": {"iss": "other"},
        "wrong_audience": {"aud": "other"},
        "unknown_actor": {"sub": str(uuid4())},
        "stale_role": {"role": "admin"},
        "invalid_id": {"sub": "invalid"},
        "invalid_exp": {"exp": []},
        "future": {"iat": int(time.time()) + 3600},
    }
    if case == "missing_exp":
        del claims["exp"]
    elif case == "wrong_key":
        key = "different-key" * 4
    else:
        claims.update(changes[case])
    invalid = jwt.encode(claims, key, algorithm="HS256")
    response = await client.get("/api/actors/me", headers=auth(invalid))
    assert_unauthorized(response)
    assert invalid not in response.text


async def test_role_and_owner_are_separate_checks(app, client, identities):
    @app.get("/probe/{owner_id}")
    async def read(
        owner_id: UUID, actor: Annotated[Actor, Depends(require_roles(Role.RIDER))]
    ):
        require_owner(actor, owner_id)
        return {"ok": True}

    for role, actor in identities.items():
        headers = auth(issue_token(actor, app.state.settings))
        response = await client.get(f"/probe/{actor.id}", headers=headers)
        if role == Role.RIDER:
            assert response.status_code == 200
            response = await client.get(f"/probe/{uuid4()}", headers=headers)
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "FORBIDDEN"


def test_jwt_secret_must_be_configured(monkeypatch):
    monkeypatch.delenv("TOMATO_JWT_SECRET", raising=False)
    for options in [{}, {"jwt_secret": "short"}]:
        with pytest.raises(ValidationError, match="jwt_secret"):
            Settings(_env_file=None, db_password="placeholder", **options)


async def test_auth_is_documented(client):
    schema = (await client.get("/openapi.json")).json()
    assert schema["paths"]["/api/actors/me"]["get"]["security"] == [{"BearerAuth": []}]
    assert (
        schema["components"]["securitySchemes"]["BearerAuth"]["bearerFormat"] == "JWT"
    )
