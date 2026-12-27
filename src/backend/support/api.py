from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request

from backend.auth.actors import Actor, Role
from backend.auth.security import require_roles
from backend.core.errors import ErrorResponse
from backend.support.delays import DelayReason, classify_delay
from backend.support.facts import OrderFacts, get_order_facts

router = APIRouter(tags=["Support"])


class DelayReport(OrderFacts):
    reason: DelayReason | None


@router.get(
    "/api/orders/{id}/delay",
    responses={
        401: {"model": ErrorResponse, "description": "Missing or invalid bearer token"},
        403: {"model": ErrorResponse, "description": "Admin role required"},
        404: {"model": ErrorResponse, "description": "Order not found"},
        422: {"model": ErrorResponse, "description": "Invalid order UUID"},
    },
)
async def order_delay(
    id: UUID,
    request: Request,
    admin: Annotated[Actor, Depends(require_roles(Role.ADMIN))],
) -> DelayReport:
    """Inspect the current wait and supporting facts. No delivery deadline is assumed.

    status_seconds measures time in the current order status. A terminal order
    has no active wait. UNKNOWN means the data cannot explain a delay.
    """
    async with request.app.state.pool.connection() as conn:
        facts = await get_order_facts(conn, admin, id)
    return DelayReport(**facts.model_dump(), reason=classify_delay(facts))
