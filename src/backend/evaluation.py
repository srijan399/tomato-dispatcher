"""Opt-in evaluator bootstrap. No caller-supplied identity or role is accepted."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from backend.actors import Actor, Role, insert_actors
from backend.auth import issue_token
from backend.errors import ErrorResponse

router = APIRouter(tags=["Evaluation"])
Count = Annotated[int, Field(strict=True, ge=0, le=1000)]


class Coordinates(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lat: float = Field(strict=True, ge=-90, le=90)
    lng: float = Field(strict=True, ge=-180, le=180)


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
