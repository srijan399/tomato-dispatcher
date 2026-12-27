"""Order creation, retrieval and status changes."""

import json
from hashlib import sha256
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request, Response
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from backend.auth.actors import Actor, Role
from backend.auth.security import CurrentActor, require_owner, require_roles
from backend.core.errors import APIError, ErrorResponse
from backend.orders.store import (
    NewOrder,
    OrderStatus,
    get_order,
    insert_order,
    record_status,
)
from backend.orders.transitions import validate_transition

router = APIRouter(prefix="/api/orders", tags=["Orders"])


class OrderResponse(BaseModel):
    id: UUID
    status: OrderStatus
    total: int


def request_hash(draft: NewOrder) -> bytes:
    # Hash validated values so JSON formatting and field order do not affect retries.
    canonical = json.dumps(
        draft.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
    )
    return sha256(canonical.encode()).digest()


async def create_or_replay(
    conn: AsyncConnection, customer_id: UUID, key: str, draft: NewOrder
) -> OrderResponse:
    fingerprint = request_hash(draft)
    identity = (customer_id, key)
    claim = await conn.execute(
        """
        INSERT INTO order_creation_keys (customer_id, idempotency_key, request_hash)
        VALUES (%s, %s, %s)
        ON CONFLICT (customer_id, idempotency_key) DO NOTHING
        RETURNING customer_id
        """,
        (*identity, fingerprint),
    )
    if await claim.fetchone() is None:
        # A competing INSERT waits for the winner. Under READ COMMITTED this
        # separate SELECT then sees the complete, committed creation response.
        cursor = await conn.execute(
            """
            SELECT request_hash, response FROM order_creation_keys
            WHERE customer_id = %s AND idempotency_key = %s
            """,
            identity,
        )
        saved = await cursor.fetchone()
        if saved is None or saved[1] is None:
            raise RuntimeError("Missing order creation result")
        if saved[0] != fingerprint:
            raise APIError(
                409,
                "IDEMPOTENCY_KEY_REUSED",
                "This key was already used for a different order",
            )
        return OrderResponse.model_validate(saved[1])

    restaurant = await conn.execute(
        "SELECT 1 FROM actors WHERE id = %s AND role = 'restaurant' FOR KEY SHARE",
        (draft.restaurant_id,),
    )
    if await restaurant.fetchone() is None:
        raise APIError(404, "RESTAURANT_NOT_FOUND", "Restaurant not found")

    order = await insert_order(conn, customer_id, draft)
    result = OrderResponse(id=order.id, status=order.status, total=order.total)
    await conn.execute(
        """
        UPDATE order_creation_keys SET order_id = %s, response = %s
        WHERE customer_id = %s AND idempotency_key = %s
        """,
        (order.id, Jsonb(result.model_dump(mode="json")), *identity),
    )
    return result


@router.post(
    "",
    status_code=201,
    responses={
        201: {
            "description": "Order placed, or the original result of a matching retry",
            "headers": {
                "Location": {"schema": {"type": "string", "format": "uri-reference"}}
            },
        },
        400: {
            "model": ErrorResponse,
            "description": "Malformed JSON or duplicate key header",
        },
        401: {"model": ErrorResponse, "description": "Missing or invalid bearer token"},
        403: {"model": ErrorResponse, "description": "Customer role required"},
        404: {"model": ErrorResponse, "description": "Restaurant not found"},
        409: {"model": ErrorResponse, "description": "Key reused with different input"},
        422: {
            "model": ErrorResponse,
            "description": "Invalid order or missing or invalid key",
        },
    },
)
async def create_order(
    request: Request,
    response: Response,
    draft: NewOrder,
    customer: Annotated[Actor, Depends(require_roles(Role.CUSTOMER))],
    key: Annotated[
        str,
        Header(
            alias="Idempotency-Key",
            min_length=1,
            max_length=255,
            pattern=r"^[!-~]+$",
            description="Use one key per checkout and reuse it for retries.",
        ),
    ],
) -> OrderResponse:
    """Place an order. A matching retry returns the original PLACED response."""
    if len(request.headers.getlist("idempotency-key")) != 1:
        raise APIError(
            400, "INVALID_IDEMPOTENCY_KEY", "Send exactly one Idempotency-Key"
        )
    async with request.app.state.pool.connection() as conn:
        async with conn.transaction():
            result = await create_or_replay(conn, customer.id, key, draft)
    response.headers["Location"] = f"/api/orders/{result.id}"
    return result


@router.get(
    "/{id}",
    responses={
        401: {"model": ErrorResponse, "description": "Missing or invalid bearer token"},
        403: {"model": ErrorResponse, "description": "No access to this order"},
        404: {"model": ErrorResponse, "description": "Order not found"},
        422: {"model": ErrorResponse, "description": "Invalid order UUID"},
    },
)
async def read_order(
    id: UUID,
    request: Request,
    actor: Annotated[
        Actor, Depends(require_roles(Role.CUSTOMER, Role.RESTAURANT, Role.ADMIN))
    ],
) -> OrderResponse:
    """Read the current order as its customer, its restaurant or an admin."""
    async with request.app.state.pool.connection() as conn:
        order = await get_order(conn, id)
    if order is None:
        raise APIError(404, "ORDER_NOT_FOUND", "Order not found")
    if actor.role == Role.CUSTOMER:
        require_owner(actor, order.customer_id)
    elif actor.role == Role.RESTAURANT:
        require_owner(actor, order.restaurant_id)

    return OrderResponse(id=order.id, status=order.status, total=order.total)


class StatusUpdate(BaseModel, extra="forbid"):
    status: OrderStatus


@router.post(
    "/{id}/status",
    responses={
        400: {"model": ErrorResponse, "description": "Malformed JSON"},
        401: {"model": ErrorResponse, "description": "Missing or invalid bearer token"},
        403: {"model": ErrorResponse, "description": "Wrong role, owner or rider"},
        404: {"model": ErrorResponse, "description": "Order not found"},
        409: {
            "model": ErrorResponse,
            "description": "Invalid transition or unpaid order",
        },
        422: {"model": ErrorResponse, "description": "Invalid UUID or status body"},
    },
)
async def change_status(
    id: UUID, update: StatusUpdate, request: Request, actor: CurrentActor
) -> OrderResponse:
    """Change the order status and record the authenticated actor in its history."""
    async with request.app.state.pool.connection() as conn:
        # These transitions delete queued work. Lock the job before the order.
        if update.status in (OrderStatus.CANCELLED, OrderStatus.PICKED_UP):
            await conn.execute(
                "SELECT order_id FROM dispatch_jobs WHERE order_id = %s FOR UPDATE",
                (id,),
            )
        order = await get_order(conn, id, for_update=True)
        if order is None:
            raise APIError(404, "ORDER_NOT_FOUND", "Order not found")

        # A separate statement sees any payment committed while we waited for the lock.
        paid = False
        rider_id = None
        if update.status == OrderStatus.ACCEPTED:
            payment = await conn.execute(
                "SELECT 1 FROM payments WHERE order_id = %s AND amount = %s",
                (id, order.total),
            )
            paid = await payment.fetchone() is not None
        if actor.role == Role.RIDER:
            # The delivering rider can still be identified on a terminal retry.
            assignment = await conn.execute(
                """SELECT rider_id FROM assignments
                   WHERE order_id = %s AND (released_at IS NULL OR %s) FOR UPDATE""",
                (id, order.status == OrderStatus.DELIVERED),
            )
            if row := await assignment.fetchone():
                rider_id = row[0]

        validate_transition(
            order, update.status, actor, paid=paid, assigned_rider_id=rider_id
        )
        await record_status(conn, id, update.status, actor.id)

    return OrderResponse(id=id, status=update.status, total=order.total)
