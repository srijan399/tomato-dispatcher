from uuid import UUID, uuid4

import pytest

from backend.core.errors import APIError
from backend.locations.store import upsert_location
from backend.orders.store import get_order
from backend.support.facts import get_order_facts
from backend.support.tools import TOOLS, run_tool
from backend.tracking.snapshot import get_snapshot

pytestmark = pytest.mark.anyio


async def test_read_only_and_minimal(placed, order_actors, db):
    await db.execute("SET TRANSACTION READ ONLY")
    order_id = UUID(placed.json()["id"])
    facts = await get_order_facts(db, order_actors["customer"], order_id)
    assert facts.status_seconds >= 0
    assert facts.model_dump(mode="json", exclude={"status_seconds"}) == {
        "status": "PLACED",
        "paid": False,
        "assigned": False,
        "location_fresh": False,
        "eta_seconds": None,
        "offer": None,
        "dispatch_attempts": 0,
    }
    assert (
        await get_order_facts(db, order_actors["admin"], order_id)
    ).status == "PLACED"


@pytest.mark.parametrize(
    "who,code", [("other_customer", 404), ("restaurant", 403), ("rider", 403)]
)
async def test_unauthorized(ready, order_actors, db, who, code):
    with pytest.raises(APIError) as exc:
        await get_order_facts(db, order_actors[who], ready)
    assert exc.value.status_code == code


async def test_unknown_order(order_actors, db):
    with pytest.raises(APIError) as exc:
        await get_order_facts(db, order_actors["customer"], uuid4())
    assert exc.value.status_code == 404


async def test_facts_match_tracking(assigned, order_actors, db):
    customer = order_actors["customer"]
    rider = order_actors["rider"]
    order = await get_order(db, assigned)
    await upsert_location(db, rider.id, order.pickup)
    facts = await get_order_facts(db, customer, assigned)
    snapshot = await get_snapshot(db, assigned, customer.id)
    assert facts.status == snapshot.status == "READY"
    assert facts.assigned and facts.location_fresh and facts.paid
    assert facts.eta_seconds == snapshot.eta_seconds > 0
    assert str(rider.id) not in facts.model_dump_json()
    await db.execute(
        """UPDATE rider_locations SET received_at =
                        statement_timestamp() - interval '60 seconds'
                        WHERE rider_id = %s""",
        (rider.id,),
    )
    stale = await get_order_facts(db, customer, assigned)
    assert stale.assigned and not stale.location_fresh
    assert stale.eta_seconds is None


async def test_tool_allowlist_and_scope(ready, order_actors, db):
    facts = await get_order_facts(db, order_actors["customer"], ready)
    assert {tool["function"]["name"] for tool in TOOLS} == {
        "get_order_status",
        "get_delay_reason",
    }
    status = run_tool("get_order_status", "{}", facts)
    assert status["status"] == "READY"
    assert status["eta_seconds"] is None
    assert "dispatch_attempts" not in status
    delay = run_tool("get_delay_reason", "{}", facts)
    assert delay["reason"] == "DISPATCH_PENDING"
    for args in ('{"order_id":"other"}', '{"actor":"admin"}', "[]", "null", "{"):
        with pytest.raises(ValueError):
            run_tool("get_order_status", args, facts)
    with pytest.raises(ValueError):
        run_tool("cancel_order", "{}", facts)
