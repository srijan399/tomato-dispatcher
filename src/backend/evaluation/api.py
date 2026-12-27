"""Opt-in evaluator bootstrap. No caller-supplied identity or role is accepted."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from backend.auth.actors import Actor, Role, insert_actors
from backend.auth.security import issue_token
from backend.core.errors import ErrorResponse
from backend.locations.coordinates import Coordinates


async def require_evaluation(request: Request):
    # Recheck the deadline even on processes that started before it passed.
    if not request.app.state.settings.evaluation_active():
        raise HTTPException(404)
    request.app.state.limiter.check(request, "evaluation")


router = APIRouter(tags=["Evaluation"], dependencies=[Depends(require_evaluation)])
Count = Annotated[int, Field(strict=True, ge=0, le=1000)]


class ActorBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    riders: Count
    restaurants: Count
    customers: Count
    near: Coordinates
    rider_capacity: int = Field(default=2, strict=True, gt=0, le=2**31 - 1)


class Credentials(BaseModel):
    id: UUID
    token: str = Field(repr=False)


class RiderCredentials(Credentials):
    capacity: int


class BatchResult(BaseModel):
    riders: list[RiderCredentials]
    restaurants: list[Credentials]
    customers: list[Credentials]


@router.post(
    "/api/eval/actors",
    status_code=201,
    responses={400: {"model": ErrorResponse}, 422: {"model": ErrorResponse}},
)
async def create_actors(
    batch: ActorBatch, request: Request, response: Response
) -> BatchResult:
    """Create test identities and bearer tokens for evaluation."""
    settings = request.app.state.settings
    riders = [
        Actor(role=Role.RIDER, capacity=batch.rider_capacity)
        for _ in range(batch.riders)
    ]
    restaurants = [
        Actor(role=Role.RESTAURANT, lat=batch.near.lat, lng=batch.near.lng)
        for _ in range(batch.restaurants)
    ]
    customers = [Actor(role=Role.CUSTOMER) for _ in range(batch.customers)]

    def credentials(actor: Actor) -> Credentials:
        return Credentials(id=actor.id, token=issue_token(actor, settings))

    result = BatchResult(
        riders=[
            RiderCredentials(
                id=rider.id,
                token=issue_token(rider, settings),
                capacity=batch.rider_capacity,
            )
            for rider in riders
        ],
        restaurants=[credentials(actor) for actor in restaurants],
        customers=[credentials(actor) for actor in customers],
    )
    async with request.app.state.pool.connection() as conn:
        await insert_actors(conn, riders + restaurants + customers)
    response.headers["Cache-Control"] = "no-store"
    return result
