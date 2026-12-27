from contextlib import asynccontextmanager

from fastapi import FastAPI

from backend.core.config import FeatureFlags, Settings
from backend.core.database import create_pool
from backend.core.errors import ERROR_RESPONSES, register_error_handlers
from backend.core.middleware import TomatoAPI
from backend.core.rate_limit import RateLimiter
from backend.routes import register_routes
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
    app.state.limiter = RateLimiter()
    register_error_handlers(app)
    register_routes(app, eval_enabled=(settings or FeatureFlags()).evaluation_active())
    return app


app = create_app()
