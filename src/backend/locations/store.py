from uuid import UUID

from psycopg import AsyncConnection

from backend.coordinates import Coordinates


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
