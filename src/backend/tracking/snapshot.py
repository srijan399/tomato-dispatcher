from uuid import UUID

from psycopg import AsyncConnection
from psycopg.rows import class_row
from pydantic import AwareDatetime, BaseModel

from backend.locations.coordinates import Coordinates
from backend.orders.store import OrderStatus

SPEED_MPS = 5.0  # 18 km/h, constant travel speed for the MVP.


# Internal projection shared by tracking and support. Callers scope by owner
# and select only the fields needed for their response.
TRACKING_SQL = """
SELECT o.id AS order_id, o.customer_id, o.status, o.updated_at, a.rider_id,
       CASE WHEN l.position IS NOT NULL THEN json_build_object(
           'lat', ST_Y(l.position::geometry),
           'lng', ST_X(l.position::geometry)
       ) END AS location,
       l.received_at AS location_at,
       ceil(CASE o.status
           WHEN 'READY' THEN ST_Distance(l.position, o.pickup)
                           + ST_Distance(o.pickup, o.dropoff)
           WHEN 'PICKED_UP' THEN ST_Distance(l.position, o.dropoff)
           WHEN 'DELIVERED' THEN 0
       END / %s)::integer AS eta_seconds
FROM orders o
LEFT JOIN assignments a ON a.order_id = o.id AND a.released_at IS NULL
    AND o.status IN ('READY', 'PICKED_UP')
LEFT JOIN online_rider_locations l ON l.rider_id = a.rider_id
"""


class TrackingSnapshot(BaseModel):
    order_id: UUID
    status: OrderStatus
    rider_id: UUID | None
    location: Coordinates | None
    location_at: AwareDatetime | None
    eta_seconds: int | None


async def get_snapshot(
    conn: AsyncConnection, order_id: UUID, customer_id: UUID
) -> TrackingSnapshot | None:
    """Read an owned order and its remaining travel time in one database snapshot."""
    async with conn.cursor(row_factory=class_row(TrackingSnapshot)) as cursor:
        await cursor.execute(
            f"""
            SELECT order_id, status, rider_id, location, location_at, eta_seconds
            FROM ({TRACKING_SQL}) AS t
            WHERE order_id = %s AND customer_id = %s
            """,
            (SPEED_MPS, order_id, customer_id),
        )
        return await cursor.fetchone()
