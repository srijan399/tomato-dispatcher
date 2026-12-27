from datetime import UTC, datetime
from itertools import product
from uuid import uuid4

import pytest

from backend.auth.actors import Actor, Role
from backend.core.errors import APIError
from backend.orders.store import Order, OrderStatus
from backend.orders.transitions import validate_transition

CUSTOMER = Actor(role=Role.CUSTOMER)
RESTAURANT = Actor(role=Role.RESTAURANT, lat=12.97, lng=77.59)
RIDER = Actor(role=Role.RIDER, capacity=2)
ADMIN = Actor(role=Role.ADMIN)
NOW = datetime.now(UTC)
ORDER = Order(
    id=uuid4(),
    customer_id=CUSTOMER.id,
    restaurant_id=RESTAURANT.id,
    status=OrderStatus.PLACED,
    total=1299,
    pickup={"lat": 12.97, "lng": 77.59},
    dropoff={"lat": 12.92, "lng": 77.60},
    created_at=NOW,
    updated_at=NOW,
)

# Expected permissions are specified independently of the application matrix.
CANCELLATIONS = {
    ("PLACED", "CANCELLED"),
    ("ACCEPTED", "CANCELLED"),
    ("READY", "CANCELLED"),
}
KITCHEN = {("PLACED", "ACCEPTED"), ("ACCEPTED", "READY")}
DELIVERY = {("READY", "PICKED_UP"), ("PICKED_UP", "DELIVERED")}


@pytest.mark.parametrize("current,target", list(product(OrderStatus, repeat=2)))
@pytest.mark.parametrize(
    "actor,allowed",
    [
        (CUSTOMER, {("PLACED", "CANCELLED")}),
        (RESTAURANT, KITCHEN | CANCELLATIONS),
        (RIDER, DELIVERY),
        (ADMIN, CANCELLATIONS),
    ],
    ids=["customer", "restaurant", "rider", "admin"],
)
def test_transition_matrix(current, target, actor, allowed):
    order = ORDER.model_copy(update={"status": current})
    pair = (current, target)
    if pair in allowed:
        validate_transition(order, target, actor, paid=True, assigned_rider_id=RIDER.id)
    else:
        with pytest.raises(APIError) as exc:
            validate_transition(
                order, target, actor, paid=True, assigned_rider_id=RIDER.id
            )
        if pair in KITCHEN | DELIVERY | CANCELLATIONS:
            assert exc.value.status_code == 403
            assert exc.value.error.code == "FORBIDDEN"
        else:
            assert exc.value.status_code == 409
            assert exc.value.error.code == "INVALID_TRANSITION"
    assert order.status == current


@pytest.mark.parametrize(
    "current,target,actor",
    [
        ("PLACED", "CANCELLED", CUSTOMER),
        *(
            (source, dest, RESTAURANT)
            for source, dest in sorted(KITCHEN | CANCELLATIONS)
        ),
        *((source, dest, RIDER) for source, dest in sorted(DELIVERY)),
    ],
)
def test_another_actors_order_is_forbidden(current, target, actor):
    order = ORDER.model_copy(update={"status": OrderStatus(current)})
    stranger = actor.model_copy(update={"id": uuid4()})
    with pytest.raises(APIError) as exc:
        validate_transition(
            order, OrderStatus(target), stranger, paid=True, assigned_rider_id=RIDER.id
        )
    assert exc.value.status_code == 403
    assert exc.value.error.code == "FORBIDDEN"


@pytest.mark.parametrize("current,target", sorted(DELIVERY))
def test_rider_needs_an_assignment(current, target):
    order = ORDER.model_copy(update={"status": OrderStatus(current)})
    with pytest.raises(APIError) as exc:
        validate_transition(order, OrderStatus(target), RIDER, paid=True)
    assert exc.value.status_code == 403


def test_unpaid_order_cannot_be_accepted():
    with pytest.raises(APIError) as exc:
        validate_transition(ORDER, OrderStatus.ACCEPTED, RESTAURANT, paid=False)
    assert exc.value.status_code == 409
    assert exc.value.error.code == "PAYMENT_REQUIRED"


@pytest.mark.parametrize("actor", [CUSTOMER, RESTAURANT, ADMIN])
def test_cancellation_before_payment(actor):
    validate_transition(ORDER, OrderStatus.CANCELLED, actor, paid=False)
