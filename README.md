# Tomato Live

FastAPI backend for food delivery, from checkout to live rider tracking.

## Evaluation window

The [Render Blueprint](render.yaml) enables disposable test accounts and the brief's public mock payment key until **3 January 2027 at 17:22 UTC**. The deadline applies on every request. Actor issuance stops, evaluation tokens expire and the private webhook key resumes automatically. Use synthetic orders only. To close the window early, set `TOMATO_EVAL_ENABLED=false` and redeploy.

Run `uv run --locked python -m deploy.check_evaluator` after deployment. The expected codes are 201 for an empty actor batch, 404 for a correctly signed payment on a nonexistent order and 401 for tampered bytes. This probe leaves no test data.

## Mandatory checklist

**7/7 implemented · 565 tests passed locally.** In a local simulation, 100 riders completed 300 orders in 119.06 s with zero duplicate assignments or capacity violations. Run the evaluator check below to verify the live configuration.

| Requirement | How it works |
| --- | --- |
| ✅ M1 · [Auth and roles](src/backend/auth/security.py) | JWTs identify customers, restaurants, riders and admins. Handlers check roles and ownership. Pydantic validates inputs and [shared handlers](src/backend/core/errors.py) return consistent errors. |
| ✅ M2 · [Order lifecycle](src/backend/orders/transitions.py) | A locked order follows `PLACED → ACCEPTED → READY → PICKED_UP → DELIVERED` with role-specific cancellation before pickup. [Checkout](src/backend/orders/api.py) saves each customer's idempotency key, payload hash and original response together. |
| ✅ M3 · [Rider locations](src/backend/locations/store.py) | Each five-second ping updates one PostGIS row per rider. Spatial queries exclude pings aged 60 seconds or more. |
| ✅ M4 · [Dispatch](src/backend/dispatch/worker.py) | READY queues a job atomically. A worker offers it to the nearest eligible rider within 5 km by default and retries after 30 seconds. [Row locks and reservations](src/backend/dispatch/offers.py) enforce capacity. A unique order key prevents double assignment. |
| ✅ M5 · [Live tracking](src/backend/tracking/api.py) | The owning customer receives an SSE snapshot and updates at `GET /api/orders/{id}/track`. [ETA](src/backend/tracking/snapshot.py) uses remaining straight-line distance at 5 m/s. Stale positions clear the estimate. |
| ✅ M6 · [Payments](src/backend/payments/api.py) | The webhook verifies HMAC-SHA256 over the timestamp and raw body, checks freshness and amount, and rejects duplicate events or payments. The restaurant can accept only after payment. |
| ✅ M7 · [AI support](src/backend/support/api.py) | `POST /api/support/ask` accepts `order_id` and `question`. Groq selects a read-only tool. The server builds answers from current order facts, with a local fallback. Admins can inspect [delay reasons](src/backend/support/delays.py). |

## Architecture

```mermaid
flowchart TD
    C[Customer] -->|Orders and tracking| A[FastAPI + auth]
    R[Restaurant] -->|Food status| A
    D[Rider] -->|Pings and offers| A
    P[Payments] -->|Signed webhook| A
    O[Admin] -->|Delays| A
    A -->|Order and rider data| DB[(PostgreSQL + PostGIS)]
    A -->|Queue on READY| Q[dispatch_jobs table]
    Q -->|Lock due job| W[Async dispatch worker]
    W -->|Reserve nearest rider| DB
    W -->|Retry or retire job| Q
    A -->|Subscribe| T[SSE tracking]
    DB -->|Notify and refresh| T
    T -->|Status, GPS and ETA| C
    A -->|Question or delay| S[Support tools]
    S -->|Question + tools| G[Groq]
    G -->|Tool selection| S
    DB -->|Order facts| S
    S -->|Answer or report| A
```

The queue is a PostgreSQL table. The worker runs separately from HTTP requests. Riders poll for offers, then confirm pickup and delivery through the API. Tracking and support run inside the API process.

## Folders

| Folder | Responsibility |
| --- | --- |
| [src/backend/](src/backend/) | App startup and [route registration](src/backend/routes.py). |
| [core/](src/backend/core/) · [auth/](src/backend/auth/) · [evaluation/](src/backend/evaluation/) | Configuration, database access and errors · identity and permissions · opt-in test actors. |
| [orders/](src/backend/orders/) · [payments/](src/backend/payments/) | Checkout and status history · webhook verification. |
| [locations/](src/backend/locations/) · [dispatch/](src/backend/dispatch/) | Rider positions and distance queries · queue, offers and assignments. |
| [tracking/](src/backend/tracking/) · [support/](src/backend/support/) | SSE and ETA · customer answers and delay classification. |
| [migrations/](migrations/) · [docker/](docker/) | Versioned SQL · local database initialization and checks. |
| [demo/](demo/) | Run `make demo` for the [local simulator](http://127.0.0.1:8010/demo/) and [OpenAPI docs](http://127.0.0.1:8010/docs). |
| [tests/](tests/) · [.github/workflows/](.github/workflows/) | Feature and concurrency tests · CI checks. |
| [load/](load/) | Isolated HTTP load and recovery checks via `make load-smoke`, `make load-test` and `make recovery-test`. |
| [deploy/](deploy/) | Docker, HTTPS and Groq checks, plus the [Render Free](render.yaml) startup script. |
