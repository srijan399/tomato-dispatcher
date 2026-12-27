import pytest
from psycopg.errors import ForeignKeyViolation, UniqueViolation

pytestmark = pytest.mark.anyio


async def test_pending_offer_is_unique_and_history_is_preserved(
    ready, order_actors, db
):
    first = order_actors["rider"].id
    second = order_actors["other_rider"].id
    insert = "INSERT INTO offers (order_id, rider_id) VALUES (%s, %s)"
    await db.execute(insert, (ready, first))
    with pytest.raises(UniqueViolation):
        async with db.transaction():
            await db.execute(insert, (ready, second))

    await db.execute(
        "UPDATE offers SET status = 'EXPIRED' WHERE order_id = %s", (ready,)
    )
    await db.execute(insert, (ready, second))
    rows = await db.execute(
        "SELECT rider_id, status FROM offers WHERE order_id = %s ORDER BY status",
        (ready,),
    )
    assert await rows.fetchall() == [(first, "EXPIRED"), (second, "PENDING")]


async def test_offer_requires_rider(ready, order_actors, db):
    with pytest.raises(ForeignKeyViolation):
        async with db.transaction():
            await db.execute(
                "INSERT INTO offers (order_id, rider_id) VALUES (%s, %s)",
                (ready, order_actors["customer"].id),
            )


async def test_assignment_is_unique_per_order(assigned, order_actors, db):
    with pytest.raises(UniqueViolation):
        async with db.transaction():
            await db.execute(
                "INSERT INTO assignments (order_id, rider_id) VALUES (%s, %s)",
                (assigned, order_actors["other_rider"].id),
            )
