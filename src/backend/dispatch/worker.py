"""Process one due dispatch job per PostgreSQL transaction."""

import asyncio
import logging
from uuid import UUID

from psycopg import AsyncConnection, OperationalError

from backend.core.config import Settings
from backend.core.database import create_pool
from backend.dispatch.offers import is_live, reserve_nearest
from backend.orders.store import OrderStatus

log = logging.getLogger("tomato.dispatch")
IDLE_SECONDS = 0.25
RETRY_SECONDS = 2


async def process_one(conn: AsyncConnection, radius_m: int) -> UUID | None:
    """Claim and handle one job. The caller owns the transaction and its locks."""
    cursor = await conn.execute(
        """
        SELECT j.order_id, o.status
        FROM dispatch_jobs j JOIN orders o ON o.id = j.order_id
        WHERE j.due_at <= statement_timestamp()
        ORDER BY j.due_at, j.order_id
        LIMIT 1 FOR UPDATE OF j, o SKIP LOCKED
        """
    )
    job = await cursor.fetchone()
    if job is None:
        return None

    order_id, status = job
    assigned = await conn.execute(
        "SELECT 1 FROM assignments WHERE order_id = %s", (order_id,)
    )
    if status != OrderStatus.READY or await assigned.fetchone() is not None:
        await conn.execute("DELETE FROM dispatch_jobs WHERE order_id = %s", (order_id,))
        return order_id

    pending = await conn.execute(
        """SELECT id, rider_id, expires_at, clock_timestamp()
           FROM offers WHERE order_id = %s AND status = 'PENDING' FOR UPDATE""",
        (order_id,),
    )
    skip = None
    if previous := await pending.fetchone():
        offer_id, rider_id, expires_at, checked_at = previous
        if is_live(expires_at, checked_at):
            # An early wake-up must preserve the original deadline.
            await conn.execute(
                "UPDATE dispatch_jobs SET due_at = %s WHERE order_id = %s",
                (expires_at, order_id),
            )
            return order_id
        await conn.execute(
            "UPDATE offers SET status = 'EXPIRED' WHERE id = %s", (offer_id,)
        )
        skip = rider_id

    deadline = await reserve_nearest(conn, order_id, radius_m, skip)
    await conn.execute(
        """
        UPDATE dispatch_jobs
        SET attempts = attempts + 1,
            due_at = COALESCE(%s, clock_timestamp() + %s * interval '1 second')
        WHERE order_id = %s
        """,
        (deadline, RETRY_SECONDS, order_id),
    )
    return order_id


async def run() -> None:
    settings = Settings()
    async with create_pool(settings) as pool:
        log.info("Dispatch worker started")
        while True:
            try:
                async with pool.connection() as conn:
                    processed = await process_one(conn, settings.dispatch_radius_m)
            except OperationalError:
                log.warning(
                    "Database unavailable, retrying in %s seconds", RETRY_SECONDS
                )
                await asyncio.sleep(RETRY_SECONDS)
                continue
            if processed is None:
                await asyncio.sleep(IDLE_SECONDS)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run())
