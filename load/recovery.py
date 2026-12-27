"""Exercise dispatch recovery through real worker shutdowns and HTTP retries."""

import asyncio

from load.api import DispatchClient


async def recover(api: DispatchClient, worker):
    actors = await api.actors(2, 1)
    near, backup = actors["riders"]
    await api.ping(near, 0, 0)
    await api.ping(backup, 1, 0)
    oid = await api.ready(actors["customers"][0], actors["restaurants"][0])

    async def wait_for_offer(rider):
        async with asyncio.timeout(10):
            while not (offers := await api.offers(rider)):
                await asyncio.sleep(0.1)
            if len(offers) != 1 or offers[0]["order_id"] != oid:
                raise AssertionError("Expected one offer for the queued order")
            return offers[0]

    # READY committed while all workers were down. Stop after the offer commits.
    with worker():
        first = await wait_for_offer(near)
    print("Stopped the worker with a live offer. Waiting for the 30s deadline.")
    for tick in range(1, 7):
        await asyncio.sleep(5)
        await api.ping(near, 0, tick)
        await api.ping(backup, 1, tick)
    late = await api.accept(near, first)
    if late.status_code != 409 or late.json()["error"]["code"] != "OFFER_EXPIRED":
        raise AssertionError("Late acceptance must fail even without a worker")
    if await api.offers(near):
        raise AssertionError("Expired offer is still visible")
    print("Late acceptance rejected while offline. Starting a replacement worker.")

    with worker():
        second = await wait_for_offer(backup)
        accepted = await api.accept(backup, second)
        if accepted.raise_for_status().json() != second:
            raise AssertionError("Replacement offer mismatch")

    # Simulate a lost acceptance response followed by a retry after restart.
    with worker():
        retry = await api.accept(backup, second)
        if retry.status_code != 409:
            raise AssertionError("Duplicate acceptance succeeded after restart")
        await api.status(backup, oid, "PICKED_UP")
        await api.status(backup, oid, "DELIVERED")
    print("Second rider accepted, duplicate rejected, order delivered")
    return {oid}
