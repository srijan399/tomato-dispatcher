"""Customer order creation and replay of successful responses."""

import json
from hashlib import sha256
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request, Response
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from backend.actors import Actor, Role
from backend.auth import require_roles
from backend.errors import APIError, ErrorResponse
from backend.orders import NewOrder, OrderStatus, insert_order

router = APIRouter(prefix="/api/orders", tags=["Orders"])


class OrderCreated(BaseModel):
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
) -> OrderCreated:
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
        return OrderCreated.model_validate(saved[1])

    restaurant = await conn.execute(
        "SELECT 1 FROM actors WHERE id = %s AND role = 'restaurant' FOR KEY SHARE",
        (draft.restaurant_id,),
    )
    if await restaurant.fetchone() is None:
        raise APIError(404, "RESTAURANT_NOT_FOUND", "Restaurant not found")

    order = await insert_order(conn, customer_id, draft)
    result = OrderCreated(id=order.id, status=order.status, total=order.total)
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
) -> OrderCreated:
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
