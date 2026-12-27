"""Bursts of concurrent checkouts with independent rider polling and movement."""

import asyncio
from time import monotonic

from load.api import DispatchClient
from load.audit import latency


async def drive(api: DispatchClient, mode: str):
    riders, orders, timeout = {
        "load-smoke": (10, 20, 25),
        "simulate": (100, 200, 120),
        "load-test": (100, 300, 120),
    }[mode]
    actors = await api.actors(riders, orders)
    restaurant = actors["restaurants"][0]
    fleet = actors["riders"]
    accepted = set()
    delivered = set()
    ready = set()
    await asyncio.gather(*(api.ping(r, i, 0) for i, r in enumerate(fleet)))
    ping_times = []
    start = monotonic()

    async def deliver(rider, oid):
        await api.status(rider, oid, "PICKED_UP")
        await asyncio.sleep(4)
        await api.status(rider, oid, "DELIVERED")
        delivered.add(oid)

    async def ride(index, rider):
        tick = 0
        # Spread polls over each second instead of synchronizing 100 clients.
        poll = start + index / riders
        while len(delivered) < orders:
            await asyncio.sleep(max(0, poll - monotonic()))
            if monotonic() - start >= (tick + 1) * 5:
                tick += 1
                sent = monotonic()
                await api.ping(rider, index, tick)
                ping_times.append(monotonic() - sent)
            for offer in await api.offers(rider):
                response = await api.accept(rider, offer)
                oid = offer["order_id"]
                if response.raise_for_status().json() != offer or oid in accepted:
                    raise AssertionError(f"Duplicate or mismatched acceptance: {oid}")
                accepted.add(oid)
                group.create_task(deliver(rider, oid))
            poll = max(poll + 1, monotonic())

    async def submit(index, customer):
        await asyncio.sleep(max(0, start + (index // 10) * 3.9 - monotonic()))
        ready.add(await api.ready(customer, restaurant))
        if len(ready) % 50 == 0:
            print(
                f"{monotonic() - start:.1f}s ready={len(ready)} "
                f"accepted={len(accepted)} delivered={len(delivered)}"
            )

    print(f"Starting {orders} orders, {riders} riders, capacity 2")
    async with asyncio.timeout(timeout), asyncio.TaskGroup() as group:
        for i, rider in enumerate(fleet):
            group.create_task(ride(i, rider))
        for i, customer in enumerate(actors["customers"]):
            group.create_task(submit(i, customer))
    if len(ready) != orders or ready != accepted or ready != delivered:
        raise AssertionError("READY, accepted and delivered order IDs differ")
    print(f"Delivered {len(delivered)} orders in {monotonic() - start:.2f}s")
    latency("Moving rider HTTP ping", ping_times)
    return ready
