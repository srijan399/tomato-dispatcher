from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel

from backend.auth.actors import Role
from backend.auth.security import CurrentActor
from backend.core.errors import ErrorResponse

router = APIRouter(tags=["Identity"])


class Identity(BaseModel):
    id: UUID
    role: Role


@router.get("/api/actors/me", responses={401: {"model": ErrorResponse}})
async def my_identity(actor: CurrentActor) -> Identity:
    """Return the identity associated with the caller's bearer token."""
    return Identity(id=actor.id, role=actor.role)
