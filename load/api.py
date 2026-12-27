"""Drive the evaluator's public HTTP contract, including signed payments."""

import hmac
import json
from time import time

import httpx

CENTER = {"lat": 12.97, "lng": 77.59}


def auth(actor):
    return {"Authorization": "Bearer " + actor["token"]}


class DispatchClient:
    def __init__(self, http: httpx.AsyncClient, secret: str):
        self.http = http
        self.secret = secret.encode()

    async def actors(self, riders, customers):
        response = await self.http.post(
            "/api/eval/actors",
            json={
                "riders": riders,
                "rider_capacity": 2,
                "restaurants": 1,
                "customers": customers,
                "near": CENTER,
            },
        )
        return response.raise_for_status().json()

    async def ping(self, rider, index, tick):
        # A small grid around the pickup point, moving about 22 m per ping.
        point = {
            "lat": CENTER["lat"] + (index // 10) * 0.001,
            "lng": CENTER["lng"] + (index % 10) * 0.001 + tick * 0.0002,
        }
        r = await self.http.post(
            f"/api/riders/{rider['id']}/location", headers=auth(rider), json=point
        )
        r.raise_for_status()

    async def status(self, actor, order_id, target):
        r = await self.http.post(
            f"/api/orders/{order_id}/status",
            headers=auth(actor),
            json={"status": target},
        )
        if r.raise_for_status().json()["status"] != target:
            raise AssertionError(f"{order_id} did not reach {target}")

    async def ready(self, customer, restaurant):
        r = await self.http.post(
            "/api/orders",
            headers=auth(customer) | {"Idempotency-Key": "checkout"},
            json={
                "restaurant_id": restaurant["id"],
                "total": 1299,
                "dropoff": {"lat": 12.975, "lng": 77.593},
            },
        )
        order = r.raise_for_status().json()
        oid = order["id"]
        raw = json.dumps(
            {
                "id": oid,
                "type": "payment.succeeded",
                "data": {"order_id": oid, "amount": order["total"]},
            }
        ).encode()
        t = int(time())
        mac = hmac.digest(self.secret, f"{t}.".encode() + raw, "sha256").hex()
        payment = await self.http.post(
            "/api/payments/webhook",
            content=raw,
            headers={
                "Content-Type": "application/json",
                "X-Signature": f"t={t},v1={mac}",
            },
        )
        payment.raise_for_status()
        await self.status(restaurant, oid, "ACCEPTED")
        await self.status(restaurant, oid, "READY")
        return oid

    async def offers(self, rider):
        r = await self.http.get(
            f"/api/riders/{rider['id']}/offers", headers=auth(rider)
        )
        return r.raise_for_status().json()["offers"]

    async def accept(self, rider, offer):
        return await self.http.post(
            f"/api/riders/{rider['id']}/offers/{offer['offer_id']}/accept",
            headers=auth(rider),
        )
