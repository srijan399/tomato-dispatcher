"""Order placement and history on a caller-owned PostgreSQL transaction."""

from enum import StrEnum
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.rows import class_row
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from backend.locations.coordinates import Coordinates


class OrderStatus(StrEnum):
    PLACED = "PLACED"
    ACCEPTED = "ACCEPTED"
    READY = "READY"
    PICKED_UP = "PICKED_UP"
    DELIVERED = "DELIVERED"
    CANCELLED = "CANCELLED"


class NewOrder(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    restaurant_id: UUID
    total: int = Field(
        strict=True, gt=0, le=2**63 - 1, description="Total in minor currency units"
    )
    dropoff: Coordinates


class Order(NewOrder):
    id: UUID
    customer_id: UUID
    status: OrderStatus
    pickup: Coordinates
    created_at: AwareDatetime
    updated_at: AwareDatetime


class StatusChange(BaseModel):
    model_config = ConfigDict(frozen=True)

    order_id: UUID
    status: OrderStatus
    actor_id: UUID
    changed_at: AwareDatetime


_ORDER_FIELDS = """
    id, customer_id, restaurant_id, total, status, created_at, updated_at,
    json_build_object('lat', ST_Y(pickup::geometry),
                      'lng', ST_X(pickup::geometry)) AS pickup,
    json_build_object('lat', dropoff_lat, 'lng', dropoff_lng) AS dropoff
"""


async def insert_order(
    conn: AsyncConnection, customer_id: UUID, draft: NewOrder
) -> Order:
    """Use the authenticated customer ID. PostgreSQL records pickup and PLACED."""
    async with conn.cursor(row_factory=class_row(Order)) as cursor:
        await cursor.execute(
            """
            INSERT INTO orders
                (customer_id, restaurant_id, total, dropoff_lat, dropoff_lng)
            VALUES (%s, %s, %s, %s, %s)
            RETURNING """
            + _ORDER_FIELDS,
            (
                customer_id,
                draft.restaurant_id,
                draft.total,
                draft.dropoff.lat,
                draft.dropoff.lng,
            ),
        )
        order = await cursor.fetchone()
        if order is None:
            raise RuntimeError("Order insertion returned no row")
        return order


async def get_order(
    conn: AsyncConnection, order_id: UUID, *, for_update: bool = False
) -> Order | None:
    lock = " FOR UPDATE" if for_update else ""
    async with conn.cursor(row_factory=class_row(Order)) as cursor:
        await cursor.execute(
            "SELECT " + _ORDER_FIELDS + " FROM orders WHERE id = %s" + lock, (order_id,)
        )
        return await cursor.fetchone()


async def get_status_history(
    conn: AsyncConnection, order_id: UUID
) -> list[StatusChange]:
    async with conn.cursor(row_factory=class_row(StatusChange)) as cursor:
        await cursor.execute(
            """
            SELECT order_id, status, actor_id, changed_at
            FROM order_status_history WHERE order_id = %s
            ORDER BY changed_at, id
            """,
            (order_id,),
        )
        return await cursor.fetchall()


async def record_status(
    conn: AsyncConnection, order_id: UUID, target: OrderStatus, actor_id: UUID
) -> None:
    """Record a locked order change and its dispatch effects in this transaction."""
    await conn.execute(
        """
        WITH changed AS (
            UPDATE orders SET status = %s, updated_at = statement_timestamp()
            WHERE id = %s RETURNING id, status, updated_at
        )
        INSERT INTO order_status_history (order_id, status, actor_id, changed_at)
        SELECT id, status, %s, updated_at FROM changed
        """,
        (target, order_id, actor_id),
    )
    if target in (OrderStatus.CANCELLED, OrderStatus.DELIVERED):
        # Serialize release with reservations and acceptance for this rider.
        await conn.execute(
            """SELECT id FROM actors
               WHERE id = (SELECT rider_id FROM offers
                           WHERE order_id = %s AND status = 'PENDING' FOR UPDATE)
                  OR id = (SELECT rider_id FROM assignments
                           WHERE order_id = %s AND released_at IS NULL)
               ORDER BY id FOR NO KEY UPDATE""",
            (order_id, order_id),
        )
        if target == OrderStatus.CANCELLED:
            await conn.execute(
                """UPDATE offers SET status = 'CANCELLED'
                   WHERE order_id = %s AND status = 'PENDING'""",
                (order_id,),
            )
        await conn.execute(
            """UPDATE assignments SET released_at = statement_timestamp()
               WHERE order_id = %s AND released_at IS NULL""",
            (order_id,),
        )

    if target == OrderStatus.READY:
        await conn.execute(
            "INSERT INTO dispatch_jobs (order_id) VALUES (%s)", (order_id,)
        )
    elif target in (OrderStatus.CANCELLED, OrderStatus.PICKED_UP):
        await conn.execute("DELETE FROM dispatch_jobs WHERE order_id = %s", (order_id,))
