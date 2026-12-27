from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from backend.auth.actors import Actor, Role
from backend.auth.security import require_owner, require_roles
from backend.core.errors import ErrorResponse
from backend.locations.coordinates import Coordinates
from backend.locations.store import upsert_location

router = APIRouter(prefix="/api/riders", tags=["Rider locations"])


class LocationResult(BaseModel):
    updated: bool


@router.post(
    "/{id}/location",
    responses={
        400: {"model": ErrorResponse, "description": "Malformed JSON"},
        401: {"model": ErrorResponse, "description": "Missing or invalid bearer token"},
        403: {"model": ErrorResponse, "description": "Only this rider can send a ping"},
        422: {"model": ErrorResponse, "description": "Invalid UUID or coordinates"},
    },
)
async def update_location(
    id: UUID,
    point: Coordinates,
    request: Request,
    rider: Annotated[Actor, Depends(require_roles(Role.RIDER))],
) -> LocationResult:
    """Ping every five seconds. A superseded ping returns updated=false."""
    require_owner(rider, id)
    async with request.app.state.pool.connection() as conn:
        updated = await upsert_location(conn, rider.id, point)
    return LocationResult(updated=updated)
