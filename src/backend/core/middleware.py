import json
import logging
from time import perf_counter
from uuid import uuid4

from fastapi import FastAPI
from starlette.datastructures import Headers, MutableHeaders
from starlette.middleware.cors import CORSMiddleware
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from backend.core.config import Settings
from backend.core.errors import ErrorBody, error_response

access_log = logging.getLogger("tomato.access")
access_log.setLevel(logging.INFO)
if not access_log.handlers:
    access_log.addHandler(logging.StreamHandler())


class BrowserPolicy(CORSMiddleware):
    def preflight_response(self, request_headers: Headers) -> Response:
        response = super().preflight_response(request_headers)
        if response.status_code == 200:
            return response

        error = ErrorBody(
            code="CORS_REJECTED", message="CORS preflight rejected", details=[]
        )
        result = error_response(400, error)
        result.headers["Vary"] = response.headers["Vary"]
        return result


class RequestLog:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        started = perf_counter()
        request_id = str(uuid4())
        scope.setdefault("state", {})["request_id"] = request_id
        status = 500

        async def send_with_id(message: Message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = MutableHeaders(scope=message)
                headers["X-Request-ID"] = request_id
                headers.update(scope["state"].get("rate_headers", {}))
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        except Exception as exc:
            # Starlette re-raises after sending a 500. Keep raw values out of
            # the ASGI server's traceback while retaining the correlation ID.
            raise RuntimeError(
                f"Request {request_id} failed ({type(exc).__name__})"
            ) from None
        finally:
            access_log.info(
                json.dumps(
                    {
                        "request_id": request_id,
                        "method": scope["method"],
                        "route": getattr(scope.get("route"), "path", "unmatched"),
                        "status": status,
                        "latency_ms": round((perf_counter() - started) * 1000, 3),
                    }
                )
            )


class TomatoAPI(FastAPI):
    def build_middleware_stack(self) -> ASGIApp:
        # Wrap FastAPI's own 500 handler and CORS preflight short-circuits.
        self.state.settings = self.state.settings or Settings()
        cors = BrowserPolicy(
            super().build_middleware_stack(),
            allow_origins=self.state.settings.cors_origins,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"],
            allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
            expose_headers=[
                "X-Request-ID",
                "Location",
                "Retry-After",
                "RateLimit-Limit",
                "RateLimit-Remaining",
                "RateLimit-Reset",
            ],
        )
        return RequestLog(cors)
