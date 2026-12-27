"""Local demo only. Production and evaluation apps never mount these routes."""

import asyncio
import os

import uvicorn

from backend.core.config import Settings
from backend.dispatch.worker import run
from backend.main import create_app
from demo.api import install_demo


async def main():
    app = create_app(Settings(eval_enabled=True))
    install_demo(app)
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=int(os.environ.get("DEMO_PORT", "8010")),
            access_log=False,
            timeout_graceful_shutdown=2,
        )
    )
    async with asyncio.TaskGroup() as group:
        worker = group.create_task(run())
        try:
            await server.serve()
        finally:
            worker.cancel()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
