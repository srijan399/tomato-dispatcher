"""Exercise the deployment over verified loopback HTTPS using a fresh database."""

import hmac
import json
import os
import secrets
import ssl
import subprocess
import tempfile
from itertools import pairwise
from pathlib import Path
from time import monotonic, time

import httpx

EVAL_WEBHOOK_SECRET = "whsec_aiopen_r2_test"


def verify(client: httpx.Client):
    health = client.get("/").raise_for_status()
    assert health.json() == {"message": "API running"}
    client.get("/docs").raise_for_status()
    schema = client.get("/openapi.json").raise_for_status().json()
    assert "/" in schema["paths"]
    print("HTTPS: health, docs and OpenAPI OK", flush=True)

    assert client.get("/api/actors/me").status_code == 401
    batch = client.post(
        "/api/eval/actors",
        json={
            "riders": 1,
            "restaurants": 1,
            "customers": 2,
            "near": {"lat": 12.97, "lng": 77.59},
            "rider_capacity": 2,
        },
    )
    assert batch.status_code == 201
    actors = batch.json()
    for role in ("rider", "restaurant", "customer"):
        actor = actors[role + "s"][0]
        headers = {"Authorization": f"Bearer {actor['token']}"}
        me = client.get("/api/actors/me", headers=headers).raise_for_status()
        assert me.json() == {"id": actor["id"], "role": role}
    print("HTTPS: evaluation actors and bearer authentication OK", flush=True)

    rider = actors["riders"][0]
    ping_url = f"/api/riders/{rider['id']}/location"
    rider_auth = {"Authorization": f"Bearer {rider['token']}"}
    for lng in (77.59, 77.591):
        point = {"lat": 12.97, "lng": lng}
        ping = client.post(ping_url, headers=rider_auth, json=point)
        assert ping.status_code == 200 and ping.json() == {"updated": True}
    customer_auth = {"Authorization": f"Bearer {actors['customers'][0]['token']}"}
    assert client.post(ping_url, headers=customer_auth, json=point).status_code == 403
    print("HTTPS: rider location updates and ownership checks OK", flush=True)

    checkout = {
        "restaurant_id": actors["restaurants"][0]["id"],
        "total": 1299,
        "dropoff": {"lat": 12.923, "lng": 77.601},
    }
    headers = {
        "Authorization": f"Bearer {actors['customers'][0]['token']}",
        "Idempotency-Key": "probe-checkout",
    }
    first = client.post("/api/orders", headers=headers, json=checkout)
    retry = client.post("/api/orders", headers=headers, json=checkout)
    assert first.status_code == retry.status_code == 201
    order = first.json()
    assert order == {"id": order["id"], "status": "PLACED", "total": 1299}
    assert retry.json() == order
    location = f"/api/orders/{order['id']}"
    assert first.headers["location"] == retry.headers["location"] == location
    conflict = client.post(
        "/api/orders", headers=headers, json=checkout | {"total": 1300}
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"
    print("HTTPS: order creation, replay and conflict OK", flush=True)

    for actor in (actors["customers"][0], actors["restaurants"][0]):
        auth = {"Authorization": f"Bearer {actor['token']}"}
        current = client.get(location, headers=auth)
        assert current.status_code == 200
        assert current.json() == order
    other = {"Authorization": f"Bearer {actors['customers'][1]['token']}"}
    assert client.get(location, headers=other).status_code == 403
    assert client.get(location).status_code == 401
    print("HTTPS: order retrieval and ownership checks OK", flush=True)

    status_url = location + "/status"
    restaurant = {"Authorization": f"Bearer {actors['restaurants'][0]['token']}"}
    unpaid = client.post(status_url, headers=restaurant, json={"status": "ACCEPTED"})
    assert unpaid.status_code == 409
    assert unpaid.json()["error"]["code"] == "PAYMENT_REQUIRED"

    raw = json.dumps(
        {
            "id": "evt_probe",
            "type": "payment.succeeded",
            "data": {"order_id": order["id"], "amount": order["total"]},
        }
    ).encode()
    t = int(time())
    mac = hmac.digest(EVAL_WEBHOOK_SECRET.encode(), f"{t}.".encode() + raw, "sha256")
    signed = {
        "Content-Type": "application/json",
        "X-Signature": f"t={t},v1={mac.hex()}",
    }
    url = "/api/payments/webhook"
    assert client.post(url, headers=signed, content=raw + b" ").status_code == 401
    assert client.post(url, headers=signed, content=raw).status_code == 200
    assert client.post(url, headers=signed, content=raw).status_code == 409
    print("HTTPS: signed payment, tampering and replay checks OK", flush=True)

    for status in ("ACCEPTED", "READY"):
        changed = client.post(status_url, headers=restaurant, json={"status": status})
        assert changed.status_code == 200
        assert changed.json() == order | {"status": status}
    assert client.get(location, headers=headers).json()["status"] == "READY"
    print("HTTPS: unpaid acceptance blocked, paid order reached READY", flush=True)

    duplicate = client.post(status_url, headers=restaurant, json={"status": "READY"})
    assert duplicate.status_code == 409
    arrivals = []
    samples = []
    with client.stream("GET", "/_probe") as response:
        response.raise_for_status()
        assert response.headers["content-type"].startswith("text/event-stream")
        for line in response.iter_lines():
            if line.startswith("data: "):
                assert " queued=1 nearby=1 " in line
                samples.append(line)
                arrivals.append(monotonic())
                print(f"+{arrivals[-1] - arrivals[0]:.2f}s {line}", flush=True)
                assert line.startswith("data: tomato_test PostGIS ")
    assert len(arrivals) == 3, "Expected three probe signals"
    assert samples[-1].endswith(" pending=1 attempts=1"), "Expected one live offer"
    gaps = [b - a for a, b in pairwise(arrivals)]
    assert min(gaps) > 0.4, "SSE events arrived in a buffered burst"
    offers_url = f"/api/riders/{rider['id']}/offers"
    listing = client.get(offers_url, headers=rider_auth).raise_for_status().json()
    (offer,) = listing["offers"]
    assert listing == {
        "offers": [{"order_id": order["id"], "offer_id": offer["offer_id"]}]
    }
    accept_url = f"{offers_url}/{offer['offer_id']}/accept"
    accepted = client.post(accept_url, headers=rider_auth)
    assert accepted.status_code == 200 and accepted.json() == offer
    assert client.post(accept_url, headers=rider_auth).status_code == 409
    assert client.get(offers_url, headers=rider_auth).json() == {"offers": []}
    assert client.get(location, headers=headers).json()["status"] == "READY"
    print("HTTPS: rider listed and accepted one offer, duplicate rejected", flush=True)
    cancel = {"status": "CANCELLED"}
    assert client.post(status_url, headers=restaurant, json=cancel).status_code == 200
    assert client.post(status_url, headers=restaurant, json=cancel).status_code == 409
    assert client.get(location, headers=headers).json()["status"] == "CANCELLED"
    print(
        "HTTPS: READY queued once, one live offer and cancellation verified", flush=True
    )
    print("PASS: worker, migrated PostGIS and incremental SSE over HTTPS")


def main():
    with tempfile.TemporaryDirectory() as certs:
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-days",
                "1",
                "-subj",
                "/CN=localhost",
                "-addext",
                "subjectAltName=IP:127.0.0.1",
                "-keyout",
                f"{certs}/key.pem",
                "-out",
                f"{certs}/cert.pem",
            ],
            check=True,
            stderr=subprocess.PIPE,
        )
        env = dict(
            os.environ,
            COMPOSE_PROJECT_NAME=f"tomato-check-{secrets.token_hex(4)}",
            COMPOSE_FILE="compose.yaml:compose.check.yaml",
            TOMATO_TEST_DB_PORT="0",
            TOMATO_DB_PASSWORD=secrets.token_hex(24),
            POSTGRES_PASSWORD=secrets.token_hex(24),
            TOMATO_JWT_SECRET=secrets.token_hex(32),
            TOMATO_WEBHOOK_SECRET=EVAL_WEBHOOK_SECRET,
            CHECK_CERTS=certs,
        )

        def run(*args, capture=False):
            return subprocess.run(
                args, check=True, env=env, text=True, capture_output=capture
            ).stdout

        compose = ["docker", "compose", "--profile", "test"]
        try:
            run("make", "migrate-test", "db-test-check")
            run(
                *compose,
                "up",
                "-d",
                "--wait",
                "--wait-timeout",
                "60",
                "proxy",
                "worker",
                "probe",
            )
            address = run(*compose, "port", "proxy", "443", capture=True).strip()
            context = ssl.create_default_context(cafile=Path(certs) / "cert.pem")
            with httpx.Client(
                base_url=f"https://{address}",
                verify=context,
                trust_env=False,
                timeout=10,
            ) as client:
                verify(client)
        except Exception:
            subprocess.run(
                [*compose, "logs", "--tail", "15", "api", "worker", "probe"], env=env
            )
            raise
        finally:
            run(*compose, "down", "--timeout", "3")


if __name__ == "__main__":
    main()
