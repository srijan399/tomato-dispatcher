"""Register feature routers and the health endpoint."""

import asyncio

from fastapi import FastAPI, HTTPException, Request, Response
from psycopg import Error as DatabaseError

from backend.auth.api import router as auth_router
from backend.dispatch.api import router as offer_router
from backend.evaluation.api import router as evaluation_router
from backend.locations.api import router as location_router
from backend.orders.api import router as order_router
from backend.payments.api import router as payment_router
from backend.support.api import router as support_router
from backend.tracking.api import router as tracking_router

RATE_LIMIT_RESPONSE = {
    "description": "Rate limit exceeded. Retry after the indicated seconds.",
    "headers": {
        name: {"schema": {"type": "integer"}}
        for name in (
            "Retry-After",
            "RateLimit-Limit",
            "RateLimit-Remaining",
            "RateLimit-Reset",
        )
    },
    "content": {
        "application/json": {"schema": {"$ref": "#/components/schemas/ErrorResponse"}}
    },
}


def register_routes(app: FastAPI, *, eval_enabled: bool) -> None:
    routers = [
        auth_router,
        location_router,
        offer_router,
        order_router,
        tracking_router,
        payment_router,
        support_router,
    ]
    if eval_enabled:
        routers.append(evaluation_router)
    for router in routers:
        app.include_router(router, responses={429: RATE_LIMIT_RESPONSE})

    @app.get("/")
    async def root():
        return {"message": "API running"}

    @app.get("/health", responses={503: {"description": "Database unavailable"}})
    async def health(request: Request, response: Response):
        """Check API and database connectivity without exposing configuration."""
        response.headers["Cache-Control"] = "no-store"
        try:
            async with asyncio.timeout(3), request.app.state.pool.connection() as conn:
                await conn.execute("SELECT 1")
        except (DatabaseError, TimeoutError):
            raise HTTPException(503) from None
        return {"status": "ok"}
