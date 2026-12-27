"""Mounted only during the local deployment rehearsal."""

import asyncio

from fastapi.responses import StreamingResponse

from backend.core.config import Settings
from backend.core.database import create_pool
from backend.locations.store import nearby_riders
from backend.main import create_app


async def observe_queue():
    settings = Settings()
    async with create_pool(settings) as pool:
        while True:
            async with pool.connection() as conn:
                cursor = await conn.execute(
                    """SELECT order_id, attempts FROM dispatch_jobs
                       ORDER BY due_at, order_id"""
                )
                jobs = await cursor.fetchall()
                nearby = []
                if jobs:
                    nearby = await nearby_riders(
                        conn, jobs[0][0], settings.dispatch_radius_m
                    )
                await conn.execute(
                    """
                    SELECT pg_notify('probe', current_database() || ' PostGIS ' ||
                        postgis_lib_version() || ' migration ' || version ||
                        ' queued=' || %s::text || ' nearby=' || %s::text ||
                        ' pending=' || (SELECT count(*) FROM offers
                            WHERE status = 'PENDING'
                            AND expires_at > statement_timestamp()) ||
                        ' attempts=' || %s::text)
                    FROM schema_migrations ORDER BY version DESC LIMIT 1
                    """,
                    (len(jobs), len(nearby), jobs[0][1] if jobs else 0),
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
    asyncio.run(observe_queue())
