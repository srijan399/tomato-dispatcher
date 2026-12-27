"""Bearer authentication and reusable authorization checks."""

from time import time
from typing import Annotated
from uuid import UUID

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from backend.auth.actors import Actor, Role, get_actor
from backend.core.config import Settings
from backend.core.errors import APIError

ISSUER = "tomato-dispatcher"
AUDIENCE = "tomato-api"
bearer = HTTPBearer(scheme_name="BearerAuth", bearerFormat="JWT", auto_error=False)


def issue_token(actor: Actor, settings: Settings) -> str:
    now = int(time())
    expires = now + settings.jwt_ttl_seconds
    if settings.eval_enabled and settings.eval_until is not None:
        expires = min(expires, int(settings.eval_until.timestamp()))
    return jwt.encode(
        {
            "sub": str(actor.id),
            "role": actor.role.value,
            "iss": ISSUER,
            "aud": AUDIENCE,
            "iat": now,
            "exp": expires,
        },
        settings.jwt_secret.get_secret_value(),
        algorithm="HS256",
    )


def unauthorized() -> APIError:
    return APIError(
        401,
        "UNAUTHORIZED",
        "A valid bearer token is required",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def current_actor(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> Actor:
    try:
        if not credentials or len(request.headers.getlist("authorization")) != 1:
            raise jwt.InvalidTokenError
        claims = jwt.decode(
            credentials.credentials,
            request.app.state.settings.jwt_secret.get_secret_value(),
            algorithms=["HS256"],
            audience=AUDIENCE,
            issuer=ISSUER,
            options={"require": ["sub", "role", "iss", "aud", "iat", "exp"]},
        )
        actor_id = UUID(claims["sub"])
        role = Role(claims["role"])
    except (jwt.InvalidTokenError, ValueError, TypeError, OverflowError):
        request.app.state.limiter.check(request, "invalid_auth")
        raise unauthorized() from None

    group = "support" if request.scope["route"].path == "/api/support/ask" else "actor"
    request.app.state.limiter.check(request, group, actor_id)
    async with request.app.state.pool.connection() as conn:
        actor = await get_actor(conn, actor_id)
    if actor is None or actor.role != role:
        raise unauthorized()
    request.state.token_expires_at = int(claims["exp"])
    return actor


CurrentActor = Annotated[Actor, Depends(current_actor)]


def require_roles(*roles: Role):
    async def check(actor: CurrentActor) -> Actor:
        if actor.role not in roles:
            raise APIError(403, "FORBIDDEN", "This action is not permitted")
        return actor

    return check


def require_owner(actor: Actor, owner_id: UUID) -> None:
    if actor.id != owner_id:
        raise APIError(403, "FORBIDDEN", "This resource belongs to another actor")
