from datetime import datetime
from uuid import UUID

from psycopg import AsyncConnection, Rollback

from backend.core.errors import APIError
from backend.locations.store import nearby_riders


def is_live(expires_at: datetime, checked_at: datetime) -> bool:
    """Both timestamps come from PostgreSQL. The deadline itself is too late."""
    return checked_at < expires_at


async def reserve_nearest(
    conn: AsyncConnection, order_id: UUID, radius_m: int, skip: UUID | None
) -> datetime | None:
    """The worker holds the job and order locks until the offer commits."""
    candidates = await nearby_riders(conn, order_id, radius_m, available_only=True)
    for rider_id, _ in candidates:
        if rider_id == skip:
            continue
        async with conn.transaction() as attempt:
            await conn.execute(
                "SELECT id FROM actors WHERE id = %s FOR NO KEY UPDATE", (rider_id,)
            )
            # A new statement sees reservations committed while waiting for this rider.
            result = await conn.execute(
                """
                INSERT INTO offers (order_id, rider_id)
                SELECT o.id, l.rider_id
                FROM orders o
                JOIN online_rider_locations l ON ST_DWithin(l.position, o.pickup, %s)
                JOIN riders_with_capacity USING (rider_id)
                WHERE o.id = %s AND l.rider_id = %s
                RETURNING expires_at
                """,
                (radius_m, order_id, rider_id),
            )
            if row := await result.fetchone():
                return row[0]
            # Release this rider's lock before trying another one.
            raise Rollback(attempt)
    return None


async def accept_offer(conn: AsyncConnection, rider_id: UUID, offer_id: UUID) -> UUID:
    """Convert a reservation in the caller's transaction. Roll back on conflict."""
    lookup = await conn.execute(
        "SELECT order_id, rider_id FROM offers WHERE id = %s", (offer_id,)
    )
    offer = await lookup.fetchone()
    if offer is None:
        raise APIError(404, "OFFER_NOT_FOUND", "Offer not found")
    order_id, owner = offer
    if owner != rider_id:
        raise APIError(403, "FORBIDDEN", "This offer belongs to another rider")

    # Match the worker and cancellation lock order. Recheck after waiting.
    await conn.execute(
        "SELECT order_id FROM dispatch_jobs WHERE order_id = %s FOR UPDATE", (order_id,)
    )
    order = await conn.execute(
        "SELECT status FROM orders WHERE id = %s FOR UPDATE", (order_id,)
    )
    current = await conn.execute(
        """SELECT status, expires_at FROM offers
           WHERE id = %s AND rider_id = %s AND order_id = %s FOR UPDATE""",
        (offer_id, rider_id, order_id),
    )
    row = await current.fetchone()
    if row is None:
        raise APIError(404, "OFFER_NOT_FOUND", "Offer not found")
    status, expires_at = row
    if status == "EXPIRED":
        raise APIError(409, "OFFER_EXPIRED", "The offer has expired")
    if status != "PENDING" or await order.fetchone() != ("READY",):
        raise APIError(409, "OFFER_NOT_PENDING", "This offer is no longer available")

    await conn.execute(
        "SELECT id FROM actors WHERE id = %s FOR NO KEY UPDATE", (rider_id,)
    )
    # Transaction start time can predate a long lock wait.
    clock = await conn.execute("SELECT clock_timestamp()")
    accepted_at = (await clock.fetchone())[0]
    if not is_live(expires_at, accepted_at):
        raise APIError(409, "OFFER_EXPIRED", "The offer has expired")

    # Stop counting this reservation before checking for a free slot. Other
    # transactions see either the original offer or the committed assignment.
    await conn.execute(
        "UPDATE offers SET status = 'ACCEPTED' WHERE id = %s", (offer_id,)
    )
    assignment = await conn.execute(
        """INSERT INTO assignments (order_id, rider_id, accepted_at)
           SELECT %s, rider_id, %s FROM riders_with_capacity
           JOIN online_rider_locations USING (rider_id)
           WHERE rider_id = %s ON CONFLICT (order_id) DO NOTHING""",
        (order_id, accepted_at, rider_id),
    )
    if not assignment.rowcount:
        raise APIError(409, "ASSIGNMENT_CONFLICT", "Rider or order unavailable")
    await conn.execute("DELETE FROM dispatch_jobs WHERE order_id = %s", (order_id,))
    return order_id
