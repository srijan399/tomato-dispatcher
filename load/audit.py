"""Check committed history in the isolated database after the HTTP run."""

from collections import Counter
from math import ceil

from psycopg import AsyncConnection

from backend.core.config import Settings
from backend.core.database import connection_options


def latency(label, values):
    samples = sorted(values)
    summary = " ".join(
        f"p{p}={samples[ceil(len(samples) * p / 100) - 1] * 1000:.1f}ms"
        for p in (50, 95, 99)
    )
    print(f"{label} n={len(samples)} {summary} max={samples[-1] * 1000:.1f}ms")


def peak_slots(intervals):
    # Accepted offers hold the same slot through delivery. Release precedes
    # reservation at an equal timestamp, giving half-open intervals.
    events = []
    for rider, capacity, start, end in intervals:
        if end is None or end <= start:
            raise AssertionError(f"Invalid reservation interval for {rider}")
        events.extend([(start, 1, rider, capacity), (end, -1, rider, capacity)])
    active = Counter()
    peak = 0
    for _, delta, rider, capacity in sorted(events):
        active[rider] += delta
        if active[rider] > capacity:
            raise AssertionError(f"Rider {rider} exceeded capacity {capacity}")
        peak = max(peak, active[rider])
    return peak


async def audit(expected):
    async with await AsyncConnection.connect(**connection_options(Settings())) as db:
        check = await db.execute("""
            SELECT (SELECT count(*) FROM orders),
                   (SELECT count(*) FROM offers WHERE status = 'ACCEPTED'),
                   (SELECT count(*) FROM assignments),
                   (SELECT count(*) FROM offers WHERE status = 'PENDING'),
                   (SELECT count(*) FROM dispatch_jobs)
        """)
        counts = await check.fetchone()
        if counts != (len(expected),) * 3 + (0, 0):
            raise AssertionError(
                f"Orders, accepts, assignments, pending, jobs: {counts}"
            )
        rows = await db.execute("""
            SELECT o.id, f.created_at - h.changed_at, a.accepted_at - h.changed_at
            FROM orders o
            JOIN order_status_history h ON h.order_id = o.id AND h.status = 'READY'
            JOIN assignments a ON a.order_id = o.id
            JOIN offers f ON f.order_id = o.id AND f.rider_id = a.rider_id
            WHERE o.status = 'DELIVERED' AND f.status = 'ACCEPTED'
              AND f.created_at >= h.changed_at
              AND a.accepted_at >= f.created_at AND a.accepted_at < f.expires_at
              AND a.released_at >= a.accepted_at
        """)
        records = await rows.fetchall()
        if (
            len(records) != len(expected)
            or {str(row[0]) for row in records} != expected
        ):
            raise AssertionError("Missing, duplicate, late or inconsistent assignment")
        intervals = await db.execute("""
            SELECT f.rider_id, r.capacity, f.created_at,
                   CASE WHEN f.status = 'ACCEPTED' THEN a.released_at
                        WHEN f.status = 'EXPIRED' THEN f.expires_at END
            FROM offers f JOIN actors r ON r.id = f.rider_id
            LEFT JOIN assignments a ON a.order_id = f.order_id
        """)
        peak = peak_slots(await intervals.fetchall())
    latency(
        "READY to accepted offer creation", [row[1].total_seconds() for row in records]
    )
    latency("READY to assignment", [row[2].total_seconds() for row in records])
    print(
        f"PASS: {len(expected)} unique assignments, peak slots/rider={peak}, "
        "no overbooking, pending offers or queued jobs"
    )
