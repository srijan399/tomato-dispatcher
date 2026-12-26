"""Exercise the deployment over verified loopback HTTPS using a fresh database."""

import os
import secrets
import ssl
import subprocess
import tempfile
from itertools import pairwise
from pathlib import Path
from time import monotonic

import httpx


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
            "customers": 1,
            "near": {"lat": 12.97, "lng": 77.59},
            "rider_capacity": 2,
        },
    )
    assert batch.status_code == 201
    for role in ("rider", "restaurant", "customer"):
        actor = batch.json()[role + "s"][0]
        headers = {"Authorization": f"Bearer {actor['token']}"}
        me = client.get("/api/actors/me", headers=headers).raise_for_status()
        assert me.json() == {"id": actor["id"], "role": role}
    print("HTTPS: evaluation actors and bearer authentication OK", flush=True)

    arrivals = []
    with client.stream("GET", "/_probe") as response:
        response.raise_for_status()
        assert response.headers["content-type"].startswith("text/event-stream")
        for line in response.iter_lines():
            if line.startswith("data: "):
                arrivals.append(monotonic())
                print(f"+{arrivals[-1] - arrivals[0]:.2f}s {line}", flush=True)
                assert line.startswith("data: tomato_test PostGIS ")
    assert len(arrivals) == 3, "Expected three worker signals"
    gaps = [b - a for a, b in pairwise(arrivals)]
    assert min(gaps) > 0.4, "SSE events arrived in a buffered burst"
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
            subprocess.run([*compose, "logs", "--tail", "15", "api", "worker"], env=env)
            raise
        finally:
            run(*compose, "down", "--timeout", "3")


if __name__ == "__main__":
    main()
