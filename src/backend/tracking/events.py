"""One PostgreSQL listener per API process. Each signal means reread the order."""

import asyncio
import logging
from collections.abc import Iterator
from contextlib import asynccontextmanager, contextmanager
from uuid import UUID

from psycopg import AsyncConnection, OperationalError
from psycopg_pool import AsyncConnectionPool

from backend.core.config import Settings
from backend.core.database import connection_options

log = logging.getLogger("tomato.tracking")


class OrderUpdates:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool
        self._listeners: dict[str, set[asyncio.Event]] = {}

    @contextmanager
    def subscribe(self, order_id: UUID) -> Iterator[asyncio.Event]:
        """Subscribe before reading. Clear the signal before each fresh snapshot."""
        key = str(order_id)
        listeners = self._listeners.setdefault(key, set())
        signal = asyncio.Event()
        listeners.add(signal)
        try:
            yield signal
        finally:
            listeners.remove(signal)
            if not listeners:
                del self._listeners[key]

    def _notify(self, order_id: str) -> None:
        for signal in self._listeners.get(order_id, ()):
            signal.set()

    async def _movement(self, payload: str) -> None:
        if not self._listeners:
            return
        try:
            rider_id = UUID(payload)
        except ValueError:
            return
        # The assignment may have committed while the ping was in flight.
        async with self._pool.connection() as conn:
            rows = await conn.execute(
                """SELECT order_id FROM assignments
                   WHERE rider_id = %s AND released_at IS NULL""",
                (rider_id,),
            )
            for (order_id,) in await rows.fetchall():
                self._notify(str(order_id))

    async def listen(self, settings: Settings, ready: asyncio.Event) -> None:
        while True:
            try:
                async with await AsyncConnection.connect(
                    **connection_options(settings), autocommit=True
                ) as conn:
                    await conn.execute("LISTEN order_changes")
                    await conn.execute("LISTEN rider_changes")
                    # A reconnect can miss notifications. Refresh all active orders.
                    for order_id in self._listeners:
                        self._notify(order_id)
                    ready.set()
                    async for notice in conn.notifies():
                        if notice.channel == "rider_changes":
                            await self._movement(notice.payload)
                        else:
                            self._notify(notice.payload)
            except OperationalError:
                if not ready.is_set():
                    raise
                log.warning("Tracking listener disconnected, retrying in one second")
                await asyncio.sleep(1)


@asynccontextmanager
async def order_updates(settings: Settings, pool: AsyncConnectionPool):
    updates = OrderUpdates(pool)
    ready = asyncio.Event()
    async with asyncio.TaskGroup() as group:
        listener = group.create_task(updates.listen(settings, ready))
        try:
            await ready.wait()
            yield updates
        finally:
            listener.cancel()
