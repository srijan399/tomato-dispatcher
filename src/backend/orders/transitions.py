"""Order lifecycle rules. The caller supplies the current stored order and facts."""

from uuid import UUID

from backend.auth.actors import Actor, Role
from backend.auth.security import require_owner
from backend.core.errors import APIError
from backend.orders.store import Order, OrderStatus

TRANSITIONS = {
    (OrderStatus.PLACED, OrderStatus.ACCEPTED): {Role.RESTAURANT},
    (OrderStatus.ACCEPTED, OrderStatus.READY): {Role.RESTAURANT},
    (OrderStatus.READY, OrderStatus.PICKED_UP): {Role.RIDER},
    (OrderStatus.PICKED_UP, OrderStatus.DELIVERED): {Role.RIDER},
    (OrderStatus.PLACED, OrderStatus.CANCELLED): {
        Role.CUSTOMER,
        Role.RESTAURANT,
        Role.ADMIN,
    },
    (OrderStatus.ACCEPTED, OrderStatus.CANCELLED): {Role.RESTAURANT, Role.ADMIN},
    (OrderStatus.READY, OrderStatus.CANCELLED): {Role.RESTAURANT, Role.ADMIN},
}


def validate_transition(
    order: Order,
    target: OrderStatus,
    actor: Actor,
    *,
    paid: bool = False,
    assigned_rider_id: UUID | None = None,
) -> None:
    """Raise an API error for a forbidden action or a conflicting order state."""
    if actor.role == Role.CUSTOMER:
        require_owner(actor, order.customer_id)
    elif actor.role == Role.RESTAURANT:
        require_owner(actor, order.restaurant_id)
    elif actor.role == Role.RIDER and actor.id != assigned_rider_id:
        raise APIError(
            403, "FORBIDDEN", "Only the assigned rider may act on this order"
        )

    roles = TRANSITIONS.get((order.status, target))
    if roles is None:
        raise APIError(
            409, "INVALID_TRANSITION", f"Cannot move from {order.status} to {target}"
        )
    if actor.role not in roles:
        raise APIError(403, "FORBIDDEN", "This role cannot make that status change")
    if target == OrderStatus.ACCEPTED and not paid:
        raise APIError(
            409, "PAYMENT_REQUIRED", "Payment must succeed before acceptance"
        )
