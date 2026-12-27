"""Single-service entry point for Render Free. Use the direct Postgres URL."""

import asyncio
import os
import subprocess

import uvicorn
from psycopg.conninfo import conninfo_to_dict

from backend.dispatch.worker import run
from backend.main import app


def prepare_database():
    db = conninfo_to_dict(os.environ["DATABASE_URL"])
    # Keep the normal API and worker settings identical to dbmate's target.
    os.environ.update(
        TOMATO_DB_HOST=db["host"],
        TOMATO_DB_PORT=db.get("port", "5432"),
        TOMATO_DB_USER=db["user"],
        TOMATO_DB_PASSWORD=db["password"],
        TOMATO_DB_NAME=db["dbname"],
        TOMATO_DB_SSLMODE=db.get("sslmode", "require"),
    )
    subprocess.run(["dbmate", "--wait", "--no-dump-schema", "migrate"], check=True)


async def serve():
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="0.0.0.0",
            port=int(os.environ.get("PORT", "10000")),
            access_log=False,
            timeout_graceful_shutdown=10,
        )
    )
    async with asyncio.TaskGroup() as group:
        worker = group.create_task(run())
        try:
            await server.serve()
        finally:
            worker.cancel()


if __name__ == "__main__":
    prepare_database()
    asyncio.run(serve())
