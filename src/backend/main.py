from contextlib import asynccontextmanager

from fastapi import FastAPI

from backend.auth import router as auth_router
from backend.config import FeatureFlags, Settings
from backend.database import create_pool
from backend.dispatch.api import router as offer_router
from backend.errors import ERROR_RESPONSES, register_error_handlers
from backend.evaluation import router as evaluation_router
from backend.locations.api import router as location_router
from backend.middleware import TomatoAPI
from backend.order_api import router as order_router
from backend.payments.api import router as payment_router
from backend.tracking.api import router as tracking_router
from backend.tracking.events import order_updates


def create_app(settings: Settings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        config = app.state.settings or Settings()
        async with create_pool(config) as pool, order_updates(config, pool) as updates:
            await pool.wait(timeout=10)
            app.state.pool = pool
            app.state.updates = updates
            yield

    app = TomatoAPI(lifespan=lifespan, responses=ERROR_RESPONSES)
    app.state.settings = settings
    register_error_handlers(app)
    app.include_router(auth_router)
    app.include_router(location_router)
    app.include_router(offer_router)
    app.include_router(order_router)
    app.include_router(tracking_router)
    app.include_router(payment_router)
    if (settings or FeatureFlags()).eval_enabled:
        app.include_router(evaluation_router)

    @app.get("/")
    async def root():
        return {"message": "API running"}

    return app


app = create_app()
