"""Mounted only during the local deployment rehearsal."""

import asyncio

from fastapi.responses import StreamingResponse

from backend.config import Settings
from backend.database import create_pool
from backend.main import create_app


async def worker():
    async with create_pool(Settings()) as pool:
        while True:
            async with pool.connection() as conn:
                await conn.execute(
                    """
                    SELECT pg_notify('probe', current_database() || ' PostGIS ' ||
                        postgis_lib_version() || ' migration ' || version ||
                        ' due_jobs=' || (SELECT count(*) FROM dispatch_jobs
                            WHERE due_at <= statement_timestamp() AND attempts = 0))
                    FROM schema_migrations ORDER BY version DESC LIMIT 1
                    """
                )
            await asyncio.sleep(1)


app = create_app()


@app.get("/_probe", include_in_schema=False)
async def stream():
    async def events():
        async with app.state.pool.connection() as conn:
            await conn.execute("LISTEN probe")
            await conn.commit()
            try:
                async for event in conn.notifies(timeout=8, stop_after=3):
                    yield f"data: {event.payload}\n\n"
            finally:
                await conn.execute("UNLISTEN probe")

    return StreamingResponse(events(), media_type="text/event-stream")


if __name__ == "__main__":
    asyncio.run(worker())
