# Tomato Live

FastAPI backend for food delivery, from checkout to live rider tracking.

[Public API](https://tomato-dispatcher-demo.onrender.com/) · [OpenAPI docs](https://tomato-dispatcher-demo.onrender.com/docs) · [Architecture](ARCHITECTURE.md)

## Evaluation window

The [Render Blueprint](render.yaml) enables disposable test accounts and the brief's public mock payment key until **3 January 2027 at 17:22 UTC**. The deadline applies on every request. Actor issuance stops, evaluation tokens expire and the private webhook key resumes automatically. Use synthetic orders only. To close the window early, set `TOMATO_EVAL_ENABLED=false` and redeploy.

Run `uv run --locked python -m deploy.check_evaluator` after deployment. The expected codes are 201 for an empty actor batch, 404 for a correctly signed payment on a nonexistent order and 401 for tampered bytes. This probe leaves no test data.

## Mandatory checklist

**7/7 implemented locally.** In a local simulation, 100 riders completed 300 orders in 119.06 s with zero duplicate assignments or capacity violations. Live grading is pending.

| Requirement | How it works |
| --- | --- |
| ✅ M1 · [Auth and roles](src/backend/auth/security.py) | JWTs identify customers, restaurants, riders and admins. Handlers check roles and ownership. Pydantic validates inputs and [shared handlers](src/backend/core/errors.py) return consistent errors. |
| ✅ M2 · [Order lifecycle](src/backend/orders/transitions.py) | A locked order follows `PLACED → ACCEPTED → READY → PICKED_UP → DELIVERED` with role-specific cancellation before pickup. [Checkout](src/backend/orders/api.py) saves each customer's idempotency key, payload hash and original response together. |
| ✅ M3 · [Rider locations](src/backend/locations/store.py) | Each five-second ping updates one PostGIS row per rider. Spatial queries exclude pings aged 60 seconds or more. |
| ✅ M4 · [Dispatch](src/backend/dispatch/worker.py) | READY queues a job atomically. A worker offers it to the nearest eligible rider within 5 km by default and retries after 30 seconds. [Row locks and reservations](src/backend/dispatch/offers.py) enforce capacity. A unique order key prevents double assignment. |
| ✅ M5 · [Live tracking](src/backend/tracking/api.py) | The owning customer receives an SSE snapshot and updates at `GET /api/orders/{id}/track`. [ETA](src/backend/tracking/snapshot.py) uses remaining straight-line distance at 5 m/s. Stale positions clear the estimate. |
| ✅ M6 · [Payments](src/backend/payments/api.py) | The webhook verifies HMAC-SHA256 over the timestamp and raw body, checks freshness and amount, and rejects duplicate events or payments. The restaurant can accept only after payment. |
| ✅ M7 · [AI support](src/backend/support/api.py) | `POST /api/support/ask` accepts `order_id` and `question`. Groq selects a read-only tool. The server builds answers from current order facts, with a local fallback. Admins can inspect [delay reasons](src/backend/support/delays.py). |

## Run locally

Use Linux or WSL with Docker Compose v2, Make, OpenSSL, curl, iproute2 and uv.
For a disposable walkthrough, run `make demo` and open [the simulator](http://127.0.0.1:8010/demo/). Ctrl+C removes the demo database.

For the regular API, copy the [environment template](.env.example) once. Fill in the two database passwords, JWT secret and webhook secret with separate random values. Groq is optional.

```sh
test -e .env || cp .env.example .env
openssl rand -hex 32  # repeat separately for each required value
# Save those values in .env before continuing.
uv sync --locked
make migrate
make run
```

Run `make worker` in a second terminal. Open [local API docs](http://127.0.0.1:8000/docs). See [ARCHITECTURE.md](ARCHITECTURE.md) for the diagram, data model and trade-offs.

### Test logins

Test actors use short-lived JWTs. On an isolated local database, start the API with `TOMATO_EVAL_ENABLED=true make run` and create one batch.

```sh
curl -fsS http://127.0.0.1:8000/api/eval/actors \
  -H 'Content-Type: application/json' \
  -d '{"riders":2,"restaurants":1,"customers":1,"near":{"lat":12.97,"lng":77.59},"rider_capacity":2}'
```

Use a returned token in Swagger **Authorize** or `Authorization: Bearer <token>`. The hook never issues admin credentials. The public demo accepts evaluator requests only during the grading window.

### Verification and extras

- **G1** · `make test` includes [dispatch race tests](tests/dispatch/test_races.py). Run `make check` for lint and formatting.
- **G2** · `make simulate` creates 200 orders and 100 moving riders. `make load-test` runs the 300-order workload. `make recovery-test` checks expiry during worker downtime.
- **Bonus** · [Rate limiting](src/backend/core/rate_limit.py) is enabled. Route batching and surge-aware assignment remain open.

### Rate limits

Each actor gets 1,800 API requests per minute and a separate 60 support requests. Opening an SSE stream counts once. Per client IP, the evaluator allows 600 batches per minute, the webhook allows 1,200 requests and invalid bearer authentication allows 300 attempts. Health and docs are exempt.

Check `RateLimit-Limit`, `RateLimit-Remaining` and `RateLimit-Reset` (seconds). On HTTP 429, wait the seconds in `Retry-After` before retrying. Run `uv run --locked pytest -q tests/core/test_rate_limit.py` after `make migrate-test` to verify locally.

### AI usage log

| Stage | Assistance and verification |
| --- | --- |
| Design and implementation | Codex assisted with the schema, API, dispatch, SSE, demo, deployment and documentation. Verification includes pytest against PostGIS, HTTP simulations and a browser walkthrough. |
| Runtime support | Groq selects read-only tools for delivery questions. Live sample questions and offline tests cover incorrect calls, outages and fabricated answers. |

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
| [load/](load/) | Isolated HTTP load, capacity audits and recovery checks. |
| [deploy/](deploy/) | Docker, HTTPS and Groq checks, plus the [Render Free](render.yaml) startup script. |
