"""Customer-only SSE tracking with one current snapshot per change."""

import asyncio
from collections.abc import AsyncIterator
from time import time
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.sse import EventSourceResponse, ServerSentEvent

from backend.auth.actors import Actor, Role
from backend.auth.security import CurrentActor, require_roles
from backend.core.errors import ERROR_RESPONSES, APIError
from backend.orders.store import OrderStatus
from backend.tracking.snapshot import TrackingSnapshot, get_snapshot

router = APIRouter(prefix="/api/orders", tags=["Orders"])


async def subscribe(
    id: UUID,
    request: Request,
    customer: Annotated[Actor, Depends(require_roles(Role.CUSTOMER))],
):
    # Register before reading so a commit during the first query isn't lost.
    # FastAPI closes this dependency when the response ends or disconnects.
    with request.app.state.updates.subscribe(id) as changed:
        async with request.app.state.pool.connection() as conn:
            initial = await get_snapshot(conn, id, customer.id)
            if initial is None:
                exists = await conn.execute("SELECT 1 FROM orders WHERE id = %s", (id,))
                if await exists.fetchone() is None:
                    raise APIError(404, "ORDER_NOT_FOUND", "Order not found")
                raise APIError(
                    403, "FORBIDDEN", "This order belongs to another customer"
                )
        yield initial, changed


@router.get(
    "/{id}/track",
    response_class=EventSourceResponse,
    # FastAPI otherwise uses the stream media type for the JSON errors too.
    responses={
        code: {
            "description": description,
            "content": {
                "application/json": {
                    "schema": {"$ref": "#/components/schemas/ErrorResponse"}
                }
            },
        }
        for code, description in {
            401: "Missing or invalid bearer token",
            403: "Only the owning customer may track",
            404: "Order not found",
            422: "Invalid order UUID",
            **{key: info["description"] for key, info in ERROR_RESPONSES.items()},
        }.items()
    },
)
async def track_order(
    request: Request,
    customer: CurrentActor,
    subscription: Annotated[tuple[TrackingSnapshot, asyncio.Event], Depends(subscribe)],
) -> AsyncIterator[ServerSentEvent]:
    """Stream a snapshot on every connection, then full update events on change.

    Each JSON event includes order_id, status, rider_id, location (lat/lng),
    location_at and eta_seconds. Idle streams send a ping comment every 15 seconds.
    Delivery, cancellation and bearer token expiry end the stream.
    """
    current, changed = subscription
    yield ServerSentEvent(event="snapshot", data=current)
    expires = request.state.token_expires_at
    while current.status not in (OrderStatus.DELIVERED, OrderStatus.CANCELLED):
        wake_at = expires
        if current.location_at is not None:
            # No notification is generated when a rider goes silent.
            wake_at = min(expires, current.location_at.timestamp() + 60)
        try:
            await asyncio.wait_for(changed.wait(), timeout=max(0.05, wake_at - time()))
        except TimeoutError:
            pass
        if time() >= expires:
            return
        changed.clear()
        async with request.app.state.pool.connection() as conn:
            latest = await get_snapshot(conn, current.order_id, customer.id)
        if latest is None or time() >= expires:
            return
        if latest != current:
            current = latest
            yield ServerSentEvent(event="update", data=current)
