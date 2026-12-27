from typing import NamedTuple
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.rows import class_row

from backend.locations.coordinates import Coordinates


async def upsert_location(
    conn: AsyncConnection, rider_id: UUID, point: Coordinates
) -> bool:
    """Keep the most recent database receipt, even if writes finish out of order."""
    result = await conn.execute(
        """
        INSERT INTO rider_locations (rider_id, lat, lng)
        VALUES (%s, %s, %s)
        ON CONFLICT (rider_id) DO UPDATE SET
            lat = EXCLUDED.lat,
            lng = EXCLUDED.lng,
            received_at = EXCLUDED.received_at
        WHERE EXCLUDED.received_at > rider_locations.received_at
        """,
        (rider_id, point.lat, point.lng),
    )
    return result.rowcount == 1


async def is_online(conn: AsyncConnection, rider_id: UUID) -> bool:
    """A rider needs a ping strictly less than 60 seconds old."""
    result = await conn.execute(
        "SELECT 1 FROM online_rider_locations WHERE rider_id = %s", (rider_id,)
    )
    return await result.fetchone() is not None


class NearbyRider(NamedTuple):
    rider_id: UUID
    distance_m: float


async def nearby_riders(
    conn: AsyncConnection,
    order_id: UUID,
    radius_m: int,
    *,
    available_only: bool = False,
) -> list[NearbyRider]:
    """Rank online riders around the order's pickup. Optionally filter full riders."""
    async with conn.cursor(row_factory=class_row(NearbyRider)) as cursor:
        await cursor.execute(
            """
            SELECT l.rider_id, ST_Distance(l.position, o.pickup) AS distance_m
            FROM orders o
            JOIN online_rider_locations l ON ST_DWithin(l.position, o.pickup, %s)
            WHERE o.id = %s
              AND (NOT %s OR EXISTS (
                  SELECT 1 FROM riders_with_capacity r WHERE r.rider_id = l.rider_id
              ))
            ORDER BY distance_m, l.rider_id
            """,
            (radius_m, order_id, available_only),
        )
        return await cursor.fetchall()
