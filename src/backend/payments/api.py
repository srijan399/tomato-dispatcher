from time import time
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, Field

from backend.core.errors import APIError, ErrorResponse
from backend.payments.signature import valid_signature

router = APIRouter(prefix="/api/payments", tags=["Payments"])
signature_header = APIKeyHeader(
    name="X-Signature",
    scheme_name="WebhookSignature",
    description="t=<Unix seconds>,v1=<hex HMAC-SHA256 of timestamp.raw_body>",
    auto_error=False,
)


async def authenticate(
    request: Request, signature: Annotated[str | None, Depends(signature_header)]
):
    request.app.state.limiter.check(request, "payment")
    settings = request.app.state.settings
    secret = settings.webhook_secret
    if (
        settings.eval_until
        and settings.evaluation_active()
        and settings.eval_webhook_secret
    ):
        secret = settings.eval_webhook_secret
    if not secret:
        raise HTTPException(503)
    if len(request.headers.getlist("x-signature")) != 1 or not valid_signature(
        await request.body(),
        signature or "",
        secret.get_secret_value(),
        int(time()),
        settings.webhook_tolerance_seconds,
    ):
        raise APIError(401, "INVALID_SIGNATURE", "Invalid webhook signature")


class PaymentData(BaseModel, extra="forbid"):
    order_id: UUID
    amount: int = Field(strict=True, gt=0, le=2**63 - 1, description="Minor units")


class PaymentEvent(BaseModel, extra="forbid"):
    id: str = Field(max_length=255, pattern=r"^[!-~]+$")
    type: Literal["payment.succeeded"]
    data: PaymentData


@router.post(
    "/webhook",
    dependencies=[Depends(authenticate)],
    responses={
        400: {"model": ErrorResponse, "description": "Malformed JSON"},
        401: {"model": ErrorResponse, "description": "Invalid or expired signature"},
        404: {"model": ErrorResponse, "description": "Order not found"},
        409: {"model": ErrorResponse, "description": "Duplicate or unpayable order"},
        422: {"model": ErrorResponse, "description": "Invalid payment event"},
        503: {"model": ErrorResponse, "description": "Webhook secret unavailable"},
    },
)
async def webhook(request: Request, event: PaymentEvent) -> dict[str, bool]:
    """Record a signed payment once. Restaurant acceptance is a separate action."""
    data = event.data
    async with request.app.state.pool.connection() as conn:
        # Hold the order lock through commit so cancellation cannot race the check.
        cursor = await conn.execute(
            "SELECT total, status FROM orders WHERE id = %s FOR UPDATE",
            (data.order_id,),
        )
        order = await cursor.fetchone()
        if order is None:
            raise APIError(404, "ORDER_NOT_FOUND", "Order not found")
        if order[0] != data.amount:
            raise APIError(409, "AMOUNT_MISMATCH", "Amount differs from order total")
        if order[1] != "PLACED":
            raise APIError(409, "ORDER_NOT_PAYABLE", "Order cannot be paid")

        result = await conn.execute(
            """INSERT INTO payments (event_id, order_id, amount)
               VALUES (%s, %s, %s) ON CONFLICT DO NOTHING""",
            (event.id, data.order_id, data.amount),
        )
        if result.rowcount == 0:
            raise APIError(409, "PAYMENT_CONFLICT", "Event or order already paid")
    return {"received": True}
