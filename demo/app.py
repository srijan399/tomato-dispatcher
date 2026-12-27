"""Local demo only. Production and evaluation apps never mount these routes."""

import asyncio
import hmac
import os
from pathlib import Path
from time import time
from typing import Annotated
from uuid import UUID

import httpx
import uvicorn
from fastapi import APIRouter, Depends, Request, Response
from fastapi.staticfiles import StaticFiles

from backend.actors import Actor, Role
from backend.auth import require_owner, require_roles
from backend.config import Settings
from backend.dispatch.worker import run
from backend.errors import APIError
from backend.main import create_app
from backend.orders import get_order
from backend.payments.api import PaymentData, PaymentEvent

router = APIRouter(include_in_schema=False)


@router.post("/demo/orders/{id}/pay")
async def pay(
    id: UUID,
    request: Request,
    customer: Annotated[Actor, Depends(require_roles(Role.CUSTOMER))],
):
    """Simulate the payment provider, using the server's stored order total."""
    async with request.app.state.pool.connection() as conn:
        order = await get_order(conn, id)
    if order is None:
        raise APIError(404, "ORDER_NOT_FOUND", "Order not found")
    require_owner(customer, order.customer_id)
    body = (
        PaymentEvent(
            id=f"demo-{id}",
            type="payment.succeeded",
            data=PaymentData(order_id=id, amount=order.total),
        )
        .model_dump_json()
        .encode()
    )
    secret = request.app.state.settings.webhook_secret.get_secret_value()
    timestamp = int(time())
    mac = hmac.digest(secret.encode(), f"{timestamp}.".encode() + body, "sha256")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=request.app), base_url="http://demo"
    ) as client:
        result = await client.post(
            "/api/payments/webhook",
            content=body,
            headers={
                "Content-Type": "application/json",
                "X-Signature": f"t={timestamp},v1={mac.hex()}",
            },
        )
    return Response(result.content, result.status_code, media_type="application/json")


def install_demo(app):
    app.include_router(router)
    app.mount(
        "/demo", StaticFiles(directory=Path(__file__).with_name("web"), html=True)
    )


async def main():
    app = create_app(Settings(eval_enabled=True))
    install_demo(app)
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=int(os.environ.get("DEMO_PORT", "8010")),
            access_log=False,
            timeout_graceful_shutdown=2,
        )
    )
    async with asyncio.TaskGroup() as group:
        worker = group.create_task(run())
        try:
            await server.serve()
        finally:
            worker.cancel()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
