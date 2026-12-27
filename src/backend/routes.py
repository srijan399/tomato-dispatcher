"""Register feature routers and the health endpoint."""

from fastapi import FastAPI

from backend.auth.api import router as auth_router
from backend.dispatch.api import router as offer_router
from backend.evaluation.api import router as evaluation_router
from backend.locations.api import router as location_router
from backend.orders.api import router as order_router
from backend.payments.api import router as payment_router
from backend.support.api import router as support_router
from backend.tracking.api import router as tracking_router


def register_routes(app: FastAPI, *, eval_enabled: bool) -> None:
    app.include_router(auth_router)
    app.include_router(location_router)
    app.include_router(offer_router)
    app.include_router(order_router)
    app.include_router(tracking_router)
    app.include_router(payment_router)
    app.include_router(support_router)
    if eval_enabled:
        app.include_router(evaluation_router)

    @app.get("/")
    async def root():
        return {"message": "API running"}
