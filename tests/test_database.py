from pathlib import Path

import pytest

pytestmark = pytest.mark.anyio


async def test_migrations(db):
    directory = Path(__file__).resolve().parents[1] / "migrations"
    expected = {file.name.split("_")[0] for file in directory.glob("*.sql")}
    cursor = await db.execute("SELECT version FROM schema_migrations")
    assert expected
    assert {version for (version,) in await cursor.fetchall()} == expected


async def test_postgis_distance_and_radius(db):
    cursor = await db.execute(
        """
        SELECT ST_Distance(a, b), ST_DWithin(a, b, %s), ST_DWithin(a, b, %s)
        FROM (SELECT %s::geography AS a, %s::geography AS b) AS points
        """,
        (111_000, 112_000, "SRID=4326;POINT(0 0)", "SRID=4326;POINT(1 0)"),
    )
    distance, inside_small, inside_large = await cursor.fetchone()
    assert distance == pytest.approx(111_319.49, abs=1)
    assert not inside_small
    assert inside_large


@pytest.mark.parametrize("attempt", [1, 2])
async def test_fixture_rolls_back_between_tests(db, attempt):
    # Both cases must be able to create the same table, even on separate sessions.
    await db.execute("CREATE TABLE fixture_probe (attempt integer)")
    await db.execute("INSERT INTO fixture_probe VALUES (%s)", (attempt,))
    cursor = await db.execute("SELECT attempt FROM fixture_probe")
    assert await cursor.fetchall() == [(attempt,)]
