"""Classify the observed wait without guessing a deadline or a root cause."""

from enum import StrEnum

from backend.orders.store import OrderStatus
from backend.support.facts import OrderFacts


class DelayReason(StrEnum):
    PAYMENT_PENDING = "PAYMENT_PENDING"
    RESTAURANT_ACCEPTANCE_PENDING = "RESTAURANT_ACCEPTANCE_PENDING"
    PREPARATION_PENDING = "PREPARATION_PENDING"
    DISPATCH_PENDING = "DISPATCH_PENDING"
    RIDER_SEARCH = "RIDER_SEARCH"
    OFFER_PENDING = "OFFER_PENDING"
    OFFER_EXPIRED = "OFFER_EXPIRED"
    PICKUP_PENDING = "PICKUP_PENDING"
    LOCATION_UNAVAILABLE = "LOCATION_UNAVAILABLE"
    UNKNOWN = "UNKNOWN"


def classify_delay(facts: OrderFacts) -> DelayReason | None:
    if facts.status in (OrderStatus.DELIVERED, OrderStatus.CANCELLED):
        return None
    if facts.status == OrderStatus.PLACED:
        if not facts.paid:
            return DelayReason.PAYMENT_PENDING
        return DelayReason.RESTAURANT_ACCEPTANCE_PENDING
    if facts.status == OrderStatus.ACCEPTED:
        return DelayReason.PREPARATION_PENDING
    if facts.assigned and not facts.location_fresh:
        return DelayReason.LOCATION_UNAVAILABLE
    if facts.status == OrderStatus.READY:
        if facts.assigned:
            return DelayReason.PICKUP_PENDING
        if facts.offer == "pending":
            return DelayReason.OFFER_PENDING
        if facts.offer == "expired":
            return DelayReason.OFFER_EXPIRED
        if facts.dispatch_attempts:
            return DelayReason.RIDER_SEARCH
        return DelayReason.DISPATCH_PENDING
    return DelayReason.UNKNOWN
