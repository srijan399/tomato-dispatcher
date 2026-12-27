"""Verify the live grading hooks without persisting actors or orders."""

import hmac
import json
import sys
from time import time
from uuid import uuid4

import httpx

from deploy.check import EVAL_WEBHOOK_SECRET


def check(client: httpx.Client):
    actors = client.post(
        "/api/eval/actors",
        json={
            "riders": 0,
            "restaurants": 0,
            "customers": 0,
            "near": {"lat": 12.97, "lng": 77.59},
            "rider_capacity": 2,
        },
    )
    raw = json.dumps(
        {
            "id": str(uuid4()),
            "type": "payment.succeeded",
            "data": {"order_id": str(uuid4()), "amount": 1299},
        }
    ).encode()
    t = int(time())
    mac = hmac.digest(EVAL_WEBHOOK_SECRET.encode(), f"{t}.".encode() + raw, "sha256")
    headers = {
        "Content-Type": "application/json",
        "X-Signature": f"t={t},v1={mac.hex()}",
    }
    signed, forged = (
        client.post("/api/payments/webhook", content=body, headers=headers)
        for body in (raw, raw + b" ")
    )
    print(
        f"Actors {actors.status_code}, signed {signed.status_code}, "
        f"tampered {forged.status_code}"
    )
    if actors.status_code != 201 or actors.json() != {
        "riders": [],
        "restaurants": [],
        "customers": [],
    }:
        raise SystemExit("Actor provisioning is unavailable")
    if signed.status_code != 404 or signed.json()["error"]["code"] != "ORDER_NOT_FOUND":
        raise SystemExit("Expected the valid signature to reach the order lookup")
    if (
        forged.status_code != 401
        or forged.json()["error"]["code"] != "INVALID_SIGNATURE"
    ):
        raise SystemExit("Expected tampered bytes to fail signature verification")
    print("PASS: actor hook and signed webhook contract")


if __name__ == "__main__":
    url = (
        sys.argv[1]
        if len(sys.argv) > 1
        else "https://tomato-dispatcher-demo.onrender.com"
    )
    with httpx.Client(base_url=url, timeout=90) as client:
        check(client)
