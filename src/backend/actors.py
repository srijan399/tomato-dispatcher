"""Actor identities shared by authentication, orders and dispatch."""

from enum import StrEnum
from typing import Self
from uuid import UUID, uuid4

from psycopg import AsyncConnection
from psycopg.rows import class_row
from pydantic import BaseModel, ConfigDict, Field, model_validator


class Role(StrEnum):
    CUSTOMER = "customer"
    RESTAURANT = "restaurant"
    RIDER = "rider"
    ADMIN = "admin"


class Actor(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID = Field(default_factory=uuid4)
    role: Role
    capacity: int | None = Field(default=None, strict=True, gt=0, le=2**31 - 1)
    lat: float | None = Field(default=None, strict=True, ge=-90, le=90)
    lng: float | None = Field(default=None, strict=True, ge=-180, le=180)

    @model_validator(mode="after")
    def validate_role_fields(self) -> Self:
        if (self.role == Role.RIDER) != (self.capacity is not None):
            raise ValueError("Only riders must have a capacity")
        if self.role == Role.RESTAURANT:
            if self.lat is None or self.lng is None:
                raise ValueError("Restaurants require both pickup coordinates")
        elif self.lat is not None or self.lng is not None:
            raise ValueError("Only restaurants have pickup coordinates")
        return self


async def insert_actors(conn: AsyncConnection, actors: list[Actor]) -> None:
    async with conn.cursor() as cursor:
        await cursor.executemany(
            "INSERT INTO actors (id, role, capacity, lat, lng) "
            "VALUES (%s, %s, %s, %s, %s)",
            ((a.id, a.role.value, a.capacity, a.lat, a.lng) for a in actors),
        )


async def insert_actor(conn: AsyncConnection, actor: Actor) -> None:
    await insert_actors(conn, [actor])


async def get_actor(conn: AsyncConnection, actor_id: UUID) -> Actor | None:
    async with conn.cursor(row_factory=class_row(Actor)) as cursor:
        await cursor.execute(
            "SELECT id, role, capacity, lat, lng FROM actors WHERE id = %s",
            (actor_id,),
        )
        return await cursor.fetchone()
