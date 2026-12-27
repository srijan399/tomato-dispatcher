from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from backend.auth.actors import Actor, Role
from backend.auth.security import require_roles
from backend.core.errors import APIError, ErrorResponse
from backend.support.answers import SupportAnswer, answer_order
from backend.support.delays import DelayReason, classify_delay
from backend.support.facts import OrderFacts, get_order_facts
from backend.support.groq import choose_tool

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


class SupportQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    order_id: UUID
    question: str = Field(
        min_length=1, max_length=500, examples=["Where is my order?", "Why is it late?"]
    )


@router.post(
    "/api/support/ask",
    responses={
        400: {"model": ErrorResponse, "description": "Malformed JSON"},
        401: {"model": ErrorResponse, "description": "Missing or invalid bearer token"},
        403: {"model": ErrorResponse, "description": "Customer role required"},
        404: {
            "model": ErrorResponse,
            "description": "No matching order for this customer",
        },
        422: {"model": ErrorResponse, "description": "Invalid order ID or question"},
    },
)
async def ask(
    body: SupportQuestion,
    request: Request,
    customer: Annotated[Actor, Depends(require_roles(Role.CUSTOMER))],
) -> SupportAnswer:
    """Ask about your order's progress, ETA or delay.

    Groq receives the question for tool selection when configured.
    If selection fails, the local delay tool supplies status and wait details.
    A missing ETA means there is no current estimate.
    """
    pool = request.app.state.pool
    key = request.app.state.settings.groq_api_key
    if key:
        # Authorize before sending a question. Release the connection during inference.
        async with pool.connection() as conn:
            row = await conn.execute(
                "SELECT 1 FROM orders WHERE id = %s AND customer_id = %s",
                (body.order_id, customer.id),
            )
            if await row.fetchone() is None:
                raise APIError(404, "ORDER_NOT_FOUND", "Order not found")
    call = await choose_tool(body.question, key)
    async with pool.connection() as conn:
        facts = await get_order_facts(conn, customer, body.order_id)
    return answer_order(body.order_id, body.question, facts, call)
