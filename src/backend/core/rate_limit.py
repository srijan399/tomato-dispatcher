"""Minute counters for the single-process API. No extra database writes."""

from collections import Counter
from time import monotonic
from uuid import UUID

from fastapi import Request

from backend.core.errors import APIError

LIMITS = {
    "actor": 1800,
    "support": 60,
    "evaluation": 600,
    "payment": 1200,
    "invalid_auth": 300,
}


class RateLimiter:
    def __init__(self):
        self.minute = -1
        self.counts: Counter[tuple[str, UUID | str]] = Counter()

    def check(self, request: Request, group: str, actor_id: UUID | None = None):
        # Called on the API event loop. No await between checking and charging.
        minute, elapsed = divmod(int(monotonic()), 60)
        if minute != self.minute:
            self.counts.clear()
            self.minute = minute

        peer = request.client.host if request.client else "unknown"
        key = (group, actor_id or peer)
        limit = LIMITS[group]
        remaining = limit - self.counts[key]
        reset = str(60 - elapsed)
        request.state.rate_headers = {
            "RateLimit-Limit": str(limit),
            "RateLimit-Remaining": str(max(0, remaining - 1)),
            "RateLimit-Reset": reset,
        }
        if remaining <= 0:
            raise APIError(
                429,
                "TOO_MANY_REQUESTS",
                "Rate limit exceeded",
                headers={"Retry-After": reset},
            )
        self.counts[key] += 1
