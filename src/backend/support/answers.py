"""Compose customer text exclusively from the result of an authorized read."""

import re
from uuid import UUID

from pydantic import BaseModel

from backend.orders.store import OrderStatus
from backend.support.delays import DelayReason
from backend.support.facts import OrderFacts
from backend.support.tools import run_tool


class SupportAnswer(BaseModel):
    order_id: UUID
    status: OrderStatus
    eta_seconds: int | None
    delay_reason: DelayReason | None
    answer: str


STAGES = {
    OrderStatus.PLACED: "Your order has been placed.",
    OrderStatus.ACCEPTED: "The restaurant has accepted your order.",
    OrderStatus.READY: "Your order is ready for pickup.",
    OrderStatus.PICKED_UP: "Your rider has picked up your order.",
    OrderStatus.DELIVERED: "Your order has been delivered.",
    OrderStatus.CANCELLED: "Your order has been cancelled.",
}

WAITS = {
    DelayReason.PAYMENT_PENDING: "We're waiting for payment confirmation.",
    DelayReason.RESTAURANT_ACCEPTANCE_PENDING: "The restaurant hasn't accepted it yet.",
    DelayReason.PREPARATION_PENDING: "The restaurant hasn't marked it ready yet.",
    DelayReason.DISPATCH_PENDING: "Dispatch is queued.",
    DelayReason.RIDER_SEARCH: "We're still looking for a rider.",
    DelayReason.OFFER_PENDING: "We're waiting for a rider to accept the offer.",
    DelayReason.OFFER_EXPIRED: "The last rider offer timed out.",
    DelayReason.PICKUP_PENDING: "A rider is assigned but hasn't picked it up yet.",
    DelayReason.LOCATION_UNAVAILABLE: "There's no recent rider location for an ETA.",
    DelayReason.UNKNOWN: "The current tracking data doesn't explain a delay.",
}


def answer_order(
    order_id: UUID, question: str, facts: OrderFacts, call: tuple[str, str] | None
) -> SupportAnswer:
    # The delay tool includes status and ETA, so it covers both questions locally.
    fallback = ("get_delay_reason", "{}")
    # A status-only choice would omit the explanation for an explicit delay.
    if (
        call
        and call[0] == "get_order_status"
        and re.search(
            r"\b(late|delays?|delayed|waiting|taking so long)\b", question, re.I
        )
    ):
        call = fallback
    try:
        result = run_tool(*(call or fallback), facts)
    except (ValueError, RecursionError):
        result = run_tool(*fallback, facts)

    status = OrderStatus(result["status"])
    reason = result.get("reason")
    eta = result["eta_seconds"]
    parts = [STAGES[status]]
    if reason:
        parts.append(WAITS[reason])
    elif status == OrderStatus.READY:
        parts.append(
            "A rider is assigned."
            if result["assigned"]
            else "No rider is assigned yet."
        )
    if status in (OrderStatus.READY, OrderStatus.PICKED_UP):
        if eta is not None:
            parts.append(f"Estimated remaining travel time is {eta} seconds.")
        elif result["assigned"] and reason != DelayReason.LOCATION_UNAVAILABLE:
            parts.append(WAITS[DelayReason.LOCATION_UNAVAILABLE])
    return SupportAnswer(
        order_id=order_id,
        status=status,
        eta_seconds=eta,
        delay_reason=reason,
        answer=" ".join(parts),
    )
