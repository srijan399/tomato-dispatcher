"""Read-only order context. The server supplies the actor and order ID."""

from typing import Literal
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.rows import class_row
from pydantic import BaseModel

from backend.auth.actors import Actor, Role
from backend.core.errors import APIError
from backend.orders.store import OrderStatus
from backend.tracking.snapshot import SPEED_MPS, TRACKING_SQL


class OrderFacts(BaseModel, frozen=True):
    status: OrderStatus
    status_seconds: int
    paid: bool
    assigned: bool
    location_fresh: bool
    eta_seconds: int | None
    offer: Literal["pending", "expired"] | None
    dispatch_attempts: int


async def get_order_facts(
    conn: AsyncConnection, actor: Actor, order_id: UUID
) -> OrderFacts:
    """Read one consistent snapshot for the owning customer or an ops admin."""
    if actor.role not in (Role.CUSTOMER, Role.ADMIN):
        raise APIError(403, "FORBIDDEN", "Support access denied")
    async with conn.cursor(row_factory=class_row(OrderFacts)) as cursor:
        await cursor.execute(
            f"""
            SELECT t.status,
                   floor(extract(epoch FROM statement_timestamp() - t.updated_at))
                       ::integer AS status_seconds,
                   p.order_id IS NOT NULL AS paid,
                   t.rider_id IS NOT NULL AS assigned,
                   t.location_at IS NOT NULL AS location_fresh,
                   t.eta_seconds,
                   CASE WHEN f.expires_at > statement_timestamp() THEN 'pending'
                        WHEN f.id IS NOT NULL THEN 'expired' END AS offer,
                   coalesce(j.attempts, 0) AS dispatch_attempts
            FROM ({TRACKING_SQL}) AS t
            LEFT JOIN payments p ON p.order_id = t.order_id
            LEFT JOIN dispatch_jobs j ON j.order_id = t.order_id
            LEFT JOIN offers f ON f.order_id = t.order_id AND f.status = 'PENDING'
            WHERE t.order_id = %s AND (%s OR t.customer_id = %s)
            """,
            (SPEED_MPS, order_id, actor.role == Role.ADMIN, actor.id),
        )
        facts = await cursor.fetchone()
    if facts is None:
        raise APIError(404, "ORDER_NOT_FOUND", "Order not found")
    return facts
