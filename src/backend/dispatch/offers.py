from datetime import datetime
from uuid import UUID

from psycopg import AsyncConnection, Rollback

from backend.locations.store import nearby_riders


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
