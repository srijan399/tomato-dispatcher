from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel

from backend.auth.actors import Actor, Role
from backend.auth.security import require_owner, require_roles
from backend.core.errors import ErrorResponse
from backend.dispatch.offers import accept_offer

router = APIRouter(
    prefix="/api/riders/{id}/offers",
    tags=["Rider offers"],
    responses={
        401: {"model": ErrorResponse, "description": "Missing or invalid bearer token"},
        403: {"model": ErrorResponse, "description": "Only this rider has access"},
        422: {"model": ErrorResponse, "description": "Invalid UUID or query parameter"},
    },
)
Rider = Annotated[Actor, Depends(require_roles(Role.RIDER))]


class Offer(BaseModel):
    offer_id: UUID
    order_id: UUID


class Offers(BaseModel):
    offers: list[Offer]


@router.get(
    "",
    responses={
        200: {
            "headers": {
                "Link": {
                    "description": "Next page when more offers exist",
                    "schema": {"type": "string"},
                }
            }
        }
    },
)
async def list_offers(
    id: UUID,
    request: Request,
    response: Response,
    rider: Rider,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: UUID | None = None,
) -> Offers:
    """List your live offers in offer ID order. Follow Link for the next page."""
    require_owner(rider, id)
    async with request.app.state.pool.connection() as conn:
        rows = await conn.execute(
            """
            SELECT f.id, f.order_id FROM offers f JOIN orders o ON o.id = f.order_id
            WHERE f.rider_id = %s AND f.status = 'PENDING'
              AND f.expires_at > statement_timestamp() AND o.status = 'READY'
              AND NOT EXISTS (SELECT 1 FROM assignments WHERE order_id = f.order_id)
              AND (%s::uuid IS NULL OR f.id > %s)
            ORDER BY f.id LIMIT %s
            """,
            (id, cursor, cursor, limit + 1),
        )
        page = await rows.fetchall()
    if len(page) > limit:
        next_url = f"{request.url.path}?limit={limit}&cursor={page[limit - 1][0]}"
        response.headers["Link"] = f'<{next_url}>; rel="next"'
    return Offers(offers=[Offer(offer_id=f, order_id=o) for f, o in page[:limit]])


@router.post(
    "/{offerId}/accept",
    responses={
        404: {"model": ErrorResponse, "description": "Unknown offer"},
        409: {
            "model": ErrorResponse,
            "description": "Expired, unavailable or already accepted",
        },
    },
)
async def accept(id: UUID, offerId: UUID, request: Request, rider: Rider) -> Offer:
    """Accept your live offer once. The order stays READY until pickup."""
    require_owner(rider, id)
    async with request.app.state.pool.connection() as conn:
        order_id = await accept_offer(conn, id, offerId)
    return Offer(offer_id=offerId, order_id=order_id)
