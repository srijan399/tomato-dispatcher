from contextlib import asynccontextmanager

from fastapi import FastAPI

from backend.config import Settings
from backend.database import create_pool
from backend.errors import ERROR_RESPONSES, register_error_handlers


def create_app(settings: Settings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with create_pool(settings or Settings()) as pool:
            await pool.wait(timeout=10)
            app.state.pool = pool
            yield

    app = FastAPI(lifespan=lifespan, responses=ERROR_RESPONSES)
    register_error_handlers(app)

    @app.get("/")
    async def root():
        return {"message": "API running"}

    return app


app = create_app()
