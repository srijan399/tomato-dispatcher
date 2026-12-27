# Tomato Live

FastAPI backend for order dispatch and live delivery tracking.

## Local delivery demo

From the repository root in WSL or Linux with Docker Compose, Make, OpenSSL,
curl, ss (iproute2) and uv installed, run one command.

```sh
make demo
```

Open [the simulator](http://127.0.0.1:8010/demo/) and click **Run demo**.
The launcher starts a disposable PostGIS database, applies migrations and
runs the API and async worker together. No frontend build or external map
service is required. Stop with Ctrl+C to remove the demo database.

Running `make demo` again prints the existing URL. If another service uses port 8010, run
`make demo DEMO_PORT=8011` and visit [port 8011](http://127.0.0.1:8011/demo/).
The launcher checks the port before starting Docker.

- **Run demo** completes one accelerated delivery in about 25 seconds.
  **Pause** lets you advance with the red button. The backend clock keeps
  running while the controls are paused.
- For a manual walkthrough, start with **Place order**. The page repeats
  checkout with the same key, pays through the signed mock webhook and
  uses separate customer, restaurant and rider tokens. Watch **Activity**
  for the API responses and tracking events.
- After **Mark food ready**, leave the first offer unanswered for 30 seconds
  to see the worker offer it to the other rider. You can cancel before pickup.
- Once assigned, click **Live SSE** to disconnect, advance the rider, then
  click **Reconnect** to see the latest position and ETA. The illustration
  uses simulated coordinates. The backend supplies the actual ETA.
- Click **New order** after delivery or cancellation. Use one browser tab
  per demo. A refresh restores the tab's demo session.

The [demo launcher](demo/run.sh) uses fresh local secrets and a separate
Compose project. The browser holds only demo credentials in session storage.
The [mock payment provider](demo/app.py) signs the stored order amount
server-side and invokes the same webhook as the evaluator. The simulator
and payment helper are excluded from the production image and normal API.

## Local databases

Run these commands from the repository root in Linux or WSL. Install Docker
with Compose v2 or later, Make and OpenSSL. For Docker Desktop, start the
engine and enable integration with your WSL distribution.

On a **fresh checkout**, generate local credentials once. This command leaves
a nonempty `.env` untouched. If you already have settings there, add any missing
values from `.env.example`. Generate each signing secret separately with
`openssl rand -hex 32`.

```sh
if [ ! -s .env ]; then
    (umask 077
     printf 'POSTGRES_PASSWORD=%s\n' "$(openssl rand -hex 24)"
     printf 'TOMATO_DB_PASSWORD=%s\n' "$(openssl rand -hex 24)"
     printf 'TOMATO_WEBHOOK_SECRET=%s\n' "$(openssl rand -hex 32)"
     printf 'TOMATO_JWT_SECRET=%s\n' "$(openssl rand -hex 32)") > .env
    chmod 600 .env
fi
make db-up
make db-check
```

The PostGIS image initializes the extension. The SQL file under `docker/`
creates the non-superuser role `tomato` with permission to create objects
in the public schema. Use `TOMATO_DB_PASSWORD` for this role.
`POSTGRES_PASSWORD` is for the local PostgreSQL administrator only.
Keep `.env` out of Git. Initialization runs only on a fresh data directory.
Changing a password in the file alone will not rotate it in an existing database.

| Purpose | Service | Database | Local address | Storage |
| --- | --- | --- | --- | --- |
| Development | `db` | `tomato` | `127.0.0.1:55432` | Named volume |
| Tests | `db-test` | `tomato_test` | `127.0.0.1:55433` | In memory, cleared on stop |

Override the host ports with `TOMATO_DB_PORT` and `TOMATO_TEST_DB_PORT`
in `.env` if necessary. Both containers listen on port 5432 internally.
The test service is opt-in. Use only the test endpoint for test fixtures.

```sh
make db-test-up
make db-test-check
docker compose --profile test ps
```

Each check authenticates over TCP inside the target container, verifies the
database and role, creates a geography column, checks distance and radius
queries, then rolls back. Expect approximately 111,319 metres for one degree
of longitude at the equator. The command exits nonzero on failure.

Run `make db-down` to stop both services. This clears the test database and
keeps the development volume. Starting the development database again uses
the same credentials and data.

## API scaffold

With Python 3.12 and uv available, run `uv sync --locked`, `make migrate` and
`make run` after generating the local passwords.
Visit [the health endpoint](http://127.0.0.1:8000/) and
[Swagger UI](http://127.0.0.1:8000/docs). The current health endpoint checks
the API process only. Use the database checks above to verify PostGIS.

[main.py](src/backend/main.py) creates the app and manages its lifetime.
[routes.py](src/backend/routes.py) registers the feature routers. Each feature
keeps its handlers in `api.py`, with tests under the matching `tests/` folder.
Shared settings, database connections, middleware and errors live in `core/`.
The local demo keeps its server routes in [demo/api.py](demo/api.py) and
browser requests in [demo/web/api.js](demo/web/api.js).

## Dispatch worker

Run `make migrate` once. Start the API with `make run` and, in a separate
terminal in the same project, start the [dispatch worker](src/backend/dispatch/worker.py).

```sh
make worker
```

The worker logs `Dispatch worker started`. Both processes use the same
database settings. The equivalent command in the application image is
`python -m backend.dispatch.worker`. Stop the local worker with Ctrl+C.

Each transaction takes the earliest due job and locks its order using
`FOR UPDATE OF j, o SKIP LOCKED`. Another worker skips busy rows and can
process a different order. A disconnect before commit rolls back the changes
and releases the locks, so a replacement worker can immediately retry.

- A job whose order has left READY or already has an assignment is removed.
- For an unassigned READY order, the worker considers online riders inside
  the dispatch radius in distance order. It skips riders whose active
  assignments and unexpired pending offers fill their capacity.
- The worker locks the candidate's actor row, then checks location and capacity
  again in a new SQL statement. This sees the previous worker's committed
  reservation even when both workers initially saw one free slot.
- A pending offer holds one slot for 30 seconds. The job is due again at the
  offer deadline. An early wake-up preserves the deadline. At expiry the worker
  keeps the old offer as history and skips that rider for the immediate search.
  If nobody qualifies, the job retries in two seconds.
- An idle worker releases its database connection before sleeping for 250 ms.

Migration 011 adds a unique index for pending offers per order. The primary
key on `assignments.order_id` enforces one assignment per order. Migration
012 defines the capacity check used by the [reservation code](src/backend/dispatch/offers.py).
A reservation leaves the order READY. See [rider offers](#rider-offers) for
listing and acceptance.

To inspect the queue and reservations, run this in PostgreSQL.

```sql
SELECT j.order_id, j.attempts, j.due_at, f.rider_id, f.expires_at
FROM dispatch_jobs j
LEFT JOIN offers f ON f.order_id = j.order_id AND f.status = 'PENDING'
ORDER BY j.due_at, j.order_id;
```

The row remains present across retries. The attempt counter records committed
searches. Cancellation invalidates the pending offer and removes the job.
Use `make migrate-test` followed by
`uv run --locked pytest -q tests/dispatch` for worker tests. The isolated
`make deploy-check` command also runs the real worker with the API and probe.

## Settings and migrations

The API reads the `TOMATO_*` settings from the environment or local `.env`.
See [.env.example](.env.example) for defaults. The application password is
required. The API opens its Psycopg pool during startup and closes it on shutdown.
Each API process can use up to ten connections.

Run `make migrate` before `make run`. Run `make migrate-test` for the disposable
database. Each target starts its Compose service, waits for a healthy database
and runs the pinned dbmate image with the application role. These targets only
address the local Compose services. Host and port overrides affect API connections.

Add new, monotonically numbered SQL files to [migrations](migrations) with
`-- migrate:up` and `-- migrate:down` sections. Leave applied files unchanged.
Migration 001 checks PostGIS availability. Provision the extension first if the
application role cannot install it. Rolling back this migration preserves PostGIS.

## Test and lint

With Docker running and the local passwords set, use the same commands as CI.

```sh
uv sync --locked
make check
make test
```

`make test` starts the disposable PostGIS service, applies pending migrations
and runs pytest. It leaves the test service available for repeat runs.
For configuration tests alone, run `uv run --locked pytest tests/core/test_config.py`.
GitHub Actions generates fresh local passwords and tears down Compose after the run.

The HTTPX client runs the FastAPI lifespan and connects to `tomato_test` on
loopback. The `db` fixture rolls back work performed on its connection after
each test. Tests that commit through other connections, including future API
writes and worker races, must clean up their own committed records.

## Local deployment rehearsal

Start Docker Desktop with WSL integration and run these commands from the
repository root in Ubuntu. Keep your existing local passwords in `.env`.

```sh
uv sync --locked
make check
make migrate db-check
make test
make deploy-check
```

| Command | Expected result |
| --- | --- |
| `uv sync --locked` | The Python dependencies match the committed lockfile. |
| `make check` | Ruff passes and reports that files are formatted. |
| `make migrate db-check` | Starts development PostgreSQL and applies pending SQL. The spatial check reports 111319 metres and passes. |
| `make test` | Starts the test database, migrates it and runs pytest. All tests should pass. |
| `make deploy-check` | Builds the local image and checks an isolated deployment with fresh database credentials and a temporary TLS certificate. |

The deployment check prints output like this. Event times and versions can vary.

```text
HTTPS: health, docs and OpenAPI OK
HTTPS: evaluation actors and bearer authentication OK
HTTPS: rider location updates and ownership checks OK
HTTPS: order creation, replay and conflict OK
HTTPS: order retrieval and ownership checks OK
HTTPS: signed payment, tampering and replay checks OK
HTTPS: unpaid acceptance blocked, paid order reached READY
+0.00s data: tomato_test PostGIS 3.5.2 migration 013 queued=1 nearby=1 pending=1 attempts=1
+1.01s data: tomato_test PostGIS 3.5.2 migration 013 queued=1 nearby=1 pending=1 attempts=1
+2.01s data: tomato_test PostGIS 3.5.2 migration 013 queued=1 nearby=1 pending=1 attempts=1
HTTPS: rider listed and accepted one offer, duplicate rejected
HTTPS: live assignment, pickup, movement and customer isolation OK
HTTPS: reconnected with current ETA, waiting for 60s of silence
HTTPS: heartbeat, stale location, recovery and delivery verified
PASS: worker, PostGIS and customer SSE through Nginx over HTTPS
```

A separate probe reports the queue size, nearby riders, live offers and
committed attempts every second. The first sample can arrive before the worker
commits. The rehearsal repeats READY, verifies one queued job and one live
offer by the third sample, then lists and accepts it. It checks duplicate
rejection and opens two [customer streams](#live-customer-tracking). One
order is cancelled and the other is delivered. The client checks isolation,
reconnection and the 60-second location cutoff over loopback HTTPS.
Only the rehearsal mounts the separate probe code.
The normal image runs the API as a non-root user on `PORT` (default 8000).
The rehearsal removes its containers and temporary certificate on exit.
It leaves the local image, development database and regular test service intact.

To inspect the API interactively, start `make run` and visit
[Swagger UI](http://127.0.0.1:8000/docs). In a second WSL terminal run
`curl -fsS http://127.0.0.1:8000/` and expect `{"message":"API running"}`.
This development server uses HTTP. The rehearsal covers HTTPS. Stop the
development server with Ctrl+C.

### Groq account check

After `make deploy-check`, add `GROQ_API_KEY` to the ignored local `.env` and
run `make groq-check`. It requests the [Groq model list](https://console.groq.com/docs/models)
from the Docker image without sending a prompt or any order data.
Expect `PASS: Groq authenticated, N models returned.` A 401 without a key
confirms network reachability only and exits with an error. Keep the real key out of Git.

## Support tools and delay classification

The [read-only tools](src/backend/support/tools.py) accept no model-supplied
arguments. The server selects the authenticated customer's order. One
[query](src/backend/support/facts.py) reads the current stage, payment,
dispatch, active assignment and the same travel ETA used by tracking.
The result excludes identifiers, addresses, raw coordinates and tokens.

- `get_order_status` returns the stage, time in that stage, payment, assignment,
  location freshness and ETA.
- `get_delay_reason` adds dispatch attempts, the pending offer state and the
  [observed reason for waiting](src/backend/support/delays.py).

The customer question endpoint is planned for 8.3. The admin lookup runs
locally without a call to Groq.

### GET /api/orders/{id}/delay

Supply an order UUID and an admin bearer token. The evaluation hook issues
customer, rider and restaurant tokens only. The integration tests create an
admin and exercise this route locally.

```sh
curl -i -H "Authorization: Bearer $ADMIN_TOKEN" \
  "http://127.0.0.1:8000/api/orders/$ORDER_ID/delay"
```

HTTP 200 example for an order waiting on a rider's response

```json
{
  "status": "READY",
  "status_seconds": 12,
  "paid": true,
  "assigned": false,
  "location_fresh": false,
  "eta_seconds": null,
  "offer": "pending",
  "dispatch_attempts": 1,
  "reason": "OFFER_PENDING"
}
```

| Observation | Reason |
| --- | --- |
| Placed, awaiting payment or restaurant acceptance | `PAYMENT_PENDING` or `RESTAURANT_ACCEPTANCE_PENDING` |
| Accepted, awaiting READY | `PREPARATION_PENDING` |
| Ready, no offer, before or after the first worker attempt | `DISPATCH_PENDING` or `RIDER_SEARCH` |
| Offer awaiting a response or past its deadline before worker cleanup | `OFFER_PENDING` or `OFFER_EXPIRED` |
| Assigned with no fresh ping | `LOCATION_UNAVAILABLE` |
| Assigned with a fresh ping before pickup | `PICKUP_PENDING` |
| In transit with no evidence explaining the wait | `UNKNOWN` |
| Delivered or cancelled | `null` |

`status_seconds` measures time since the last status change. There is no
promised delivery time, so these codes describe the current wait without
claiming an order is overdue. Dispatch attempts count the active job only.
A missing location means the ETA is unavailable. It cannot establish why a
rider stopped sending pings.

Errors use the standard body. Expect 401 for a missing or invalid token,
403 for a non-admin, 404 for a missing order and 422 for a malformed UUID.

```sh
make migrate-test
uv run --locked pytest -q -W error tests/support
```

## HTTP error contract

JSON fields use snake_case. For errors, branch on `error.code` and the HTTP
status. The message is for people and `details` is always an array.
The OpenAPI schema at `/docs` uses `ErrorResponse` for 4XX and 5XX responses.

With `make run` running, try these in a second terminal.

```sh
curl -i http://127.0.0.1:8000/missing
curl -i -X POST http://127.0.0.1:8000/
```

The first request returns HTTP 404 with this body.

```json
{"error":{"code":"NOT_FOUND","message":"Not Found","details":[]}}
```

The second returns HTTP 405 with `METHOD_NOT_ALLOWED` and `Allow: GET`.
The successful `GET /` response stays unchanged.

| Condition | HTTP | Error code |
| --- | --- | --- |
| Malformed JSON on a JSON body endpoint | 400 | `MALFORMED_JSON` |
| Known business conflict | 409 | A domain code such as `OFFER_EXPIRED` |
| Parsed request fails validation | 422 | `VALIDATION_ERROR` |
| Unexpected exception or invalid server response | 500 | `INTERNAL_SERVER_ERROR` |

Validation returns all detected field errors together. A body field uses its
name, nested fields use zero-based dot paths such as `items.0.quantity`, and
other sources retain their prefix, such as `query.limit`.

```json
{
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "Request validation failed",
    "details": [
      {"field": "email", "message": "Field required"},
      {"field": "items.0.quantity", "message": "Value is too small"}
    ]
  }
}
```

For known client failures, raise `APIError` from `backend.core.errors` with a
4xx status, stable code and safe public message. Never include credentials,
raw input or exception text. Run `make migrate-test` followed by
`uv run --locked pytest -q tests/core/test_errors.py` to exercise the full
contract with test-only routes.

## Request IDs and CORS

Every HTTP response includes a server-generated `X-Request-ID`. Use this UUID
to find the matching JSON access log. It records the method, matched route
template (or `unmatched`), status and elapsed milliseconds. The ID is also
available to handlers as `request.state.request_id`. Caller-supplied IDs are
ignored. The project launch commands disable duplicate raw URL access logs.

No browser origins are allowed by default. To test an explicit origin, run
the following in WSL after `make migrate`.

```sh
TOMATO_CORS_ORIGINS='["http://localhost:5173"]' make run
```

In another terminal, try a normal request and a preflight.

```sh
curl -i http://127.0.0.1:8000/missing
curl -i -X OPTIONS http://127.0.0.1:8000/ \
  -H 'Origin: http://localhost:5173' \
  -H 'Access-Control-Request-Method: PATCH' \
  -H 'Access-Control-Request-Headers: authorization,content-type,idempotency-key'
```

Expect a 404 with a request ID, then a 200 with the allowed origin and a
different request ID. Changing the preflight origin to `https://unknown.test`
returns a 400 JSON error with code `CORS_REJECTED`. A simple request from an
unlisted origin can still reach the API. The browser receives no permission
to read the response. CORS does not enforce resource permissions.

## Actor identities

Migration 002 adds one `actors` table. Each UUID has one role. Python validation
and database constraints both enforce the role-specific fields.

| Role | Required role-specific fields |
| --- | --- |
| `customer` | None |
| `restaurant` | `lat` from −90 to 90 and `lng` from −180 to 180 |
| `rider` | Positive integer `capacity` |
| `admin` | None |

Only riders can have capacity. Only restaurants can have pickup coordinates.
PostGIS generates the pickup point from longitude and latitude. Moving rider
locations will be recorded separately. This migration creates no accounts.
The helpers in `src/backend/auth/actors.py` use the caller's database transaction.

```sh
make migrate
docker compose exec db psql -U tomato -d tomato -c '\d actors'
make migrate-test
uv run --locked pytest -q tests/core/test_middleware.py tests/auth/test_actors.py
```

Expect a UUID primary key, role and field checks, and a generated
`geography(Point,4326)` column. The tests insert actors in rolled-back
transactions and exercise invalid data through Python and SQL.

## Bearer authentication

Set `TOMATO_JWT_SECRET` to an independent random value of at least 32 characters.
Use the same secret across API processes. Changing it invalidates previously
issued tokens. `TOMATO_JWT_TTL_SECONDS` defaults to 3600.

`GET /api/actors/me` takes `Authorization: Bearer <token>` and returns only
the caller's `id` and `role` with HTTP 200. In Swagger UI, use **Authorize**
and enter the token alone. Missing, invalid, expired or stale credentials
return 401 with a Bearer challenge. Use this unauthenticated request to check it.

```sh
curl -i http://127.0.0.1:8000/api/actors/me
```

Protected handlers use `CurrentActor` to load the identity. Use
`require_roles(...)` for permitted roles and `require_owner(actor, owner_id)`
with the trusted resource owner ID. Both authorization failures return 403.
Admin access must be granted explicitly. The health and documentation routes
remain public.

## Evaluation actor hook

`POST /api/eval/actors` is an unauthenticated setup hook for the evaluator.
It creates database records and returns usable tokens. Leave it disabled
outside isolated evaluation environments. With the default
`TOMATO_EVAL_ENABLED=false`, the route is absent from OpenAPI and returns 404.
Restart the API after changing this setting.

To try it locally, run `make migrate`, then `TOMATO_EVAL_ENABLED=true make run`.
In a second terminal run the following from the repository root. It verifies
each token without printing it.

```sh
uv run --locked python - <<'PY'
import httpx

with httpx.Client(base_url="http://127.0.0.1:8000") as client:
    response = client.post("/api/eval/actors", json={
        "riders": 1, "restaurants": 1, "customers": 1,
        "near": {"lat": 12.97, "lng": 77.59}, "rider_capacity": 2,
    })
    response.raise_for_status()
    print(response.status_code)
    for group, rows in response.json().items():
        actor = rows[0]
        headers = {"Authorization": f"Bearer {actor['token']}"}
        identity = client.get("/api/actors/me", headers=headers).raise_for_status()
        assert identity.json()["id"] == actor["id"]
        print(group, identity.status_code, identity.json())
PY
```

Expect HTTP 201 and three HTTP 200 responses. Each POST creates a new batch.
For a disposable run, `make deploy-check` performs the same check over HTTPS
in a temporary Docker project.

Each count is a required integer from 0 to 1000. The optional positive
`rider_capacity` defaults to 2. Restaurant pickup points use the supplied
coordinates exactly. Rider locations require separate pings. A malformed
JSON body returns 400. Invalid counts, coordinates, capacity and unknown
fields such as `admins` return 422. No admin tokens are issued.

The following example abbreviates IDs and tokens.

```json
{
  "riders": [{"id": "...", "token": "...", "capacity": 2}],
  "restaurants": [{"id": "...", "token": "..."}],
  "customers": [{"id": "...", "token": "..."}]
}
```

## Rider location pings

Send `POST /api/riders/{id}/location` every five seconds with the rider UUID,
that rider's bearer token and JSON containing numeric `lat` (−90 to 90) and
`lng` (−180 to 180), inclusive. Only the authenticated rider can update their
own location. The server supplies the receipt time.

Run `make migrate`, then `TOMATO_EVAL_ENABLED=true make run` locally. In a second
terminal, this example creates one test rider and sends two positions.

```sh
uv run --locked python - <<'PY'
import time
import httpx

with httpx.Client(base_url="http://127.0.0.1:8000") as client:
    response = client.post("/api/eval/actors", json={
        "riders": 1, "restaurants": 0, "customers": 0,
        "near": {"lat": 12.97, "lng": 77.59}, "rider_capacity": 2,
    })
    rider = response.raise_for_status().json()["riders"][0]
    headers = {"Authorization": f"Bearer {rider['token']}"}
    url = f"/api/riders/{rider['id']}/location"
    for index, lng in enumerate((77.59, 77.591)):
        if index:
            time.sleep(5)
        r = client.post(url, headers=headers, json={"lat": 12.97, "lng": lng})
        print(rider["id"], r.status_code, r.json())
PY
```

Expect two `200` responses with `{"updated":true}`. Migration 008 keeps one
row per rider in `rider_locations`. PostgreSQL timestamps each write when its
statement starts. If a newer or equally recent ping has already won, the
older write leaves the row unchanged and returns `200 {"updated":false}`.
Even a stationary rider refreshes `received_at` with each newer ping.

| Status | Reason |
| --- | --- |
| 400 | Malformed JSON |
| 401 | Missing or invalid bearer token |
| 403 | Wrong role or another rider's UUID |
| 422 | Invalid UUID, missing or out-of-range coordinates, wrong types or extra fields |

The [route](src/backend/locations/api.py) validates the caller and the
[location store](src/backend/locations/store.py) writes the latest position.
PostGIS creates the geography point with longitude first.

### Online riders and pickup distance

A rider is online only while their most recent ping is less than 60 seconds
old. At exactly 60 seconds they drop out of the `online_rider_locations`
view. A new ping restores eligibility immediately, even at the same coordinates.
The last position remains stored. With 100 riders pinging every five seconds,
expect an average of 20 location writes per second.

The internal `nearby_riders(conn, order_id, radius_m)` query uses the pickup
point saved on the order. It returns online riders within the inclusive
radius, sorted by distance in metres and then rider UUID. Migration 010 adds
a GiST index on the geography point for the `ST_DWithin` radius filter.
Set `TOMATO_DISPATCH_RADIUS_M` to a positive whole number of metres.
The default is 5000. The worker passes `available_only=True` to exclude full
riders before taking locks. The default query returns all nearby online riders.

Run `make migrate-test` then `uv run --locked pytest -q tests/locations`
for ingestion, expiry, recovery, distance and tie tests. In `make deploy-check`,
the separate probe uses the first queued order and reports `nearby=1` for its
test rider without reserving a slot or changing the queue.

## Rider offers

Run `make migrate`, start the API and run `make worker` in another terminal.
The [offer routes](src/backend/dispatch/api.py) use the rider's bearer token.
Both path IDs are UUIDs. Neither request needs a body.

### List live offers

`GET /api/riders/{id}/offers` returns 200 with only that rider's pending,
unexpired offers for unassigned READY orders. An empty list is `{"offers":[]}`.
Reads leave the queue and offer history untouched. The optional `limit` defaults
to 20 and accepts 1–100. Results use ascending offer UUID order. When more
results exist, follow the `Link` header with `rel="next"` and its UUID `cursor`.
Start a new poll without a cursor to include newly issued offers.

```json
{"offers":[{"offer_id":"596253be-7992-4e00-ba86-9806c2bf9bbc","order_id":"cf26e144-1a91-4314-ad04-71da58ce69fb"}]}
```

### Accept an offer

`POST /api/riders/{id}/offers/{offerId}/accept` returns 200 with the selected
`{"offer_id":"…","order_id":"…"}` pair. The API locks the job, order, offer and
rider, then checks the PostgreSQL clock. At or after the 30-second deadline
it returns 409 even when the worker is stopped. The worker later records
EXPIRED and tries the next rider. If nobody qualifies, the two-second retry
can consider the original rider again under a new offer ID.

Acceptance converts one reservation into one assignment and deletes the
job in a single transaction. It requires a fresh rider ping and available
capacity after excluding the current reservation. The order stays READY
until the assigned rider marks it PICKED_UP.

For a local example, set `RIDER_ID` and `RIDER_TOKEN` from the same evaluation
rider. Keep sending pings near a restaurant with a paid READY order.
This example accepts the first live offer if one exists.

```sh
offers="http://127.0.0.1:8000/api/riders/$RIDER_ID/offers"
auth="Authorization: Bearer $RIDER_TOKEN"
page=$(curl -fsS -H "$auth" "$offers")
printf '%s\n' "$page"
offer_id=$(printf '%s' "$page" | jq -r '.offers[0].offer_id // empty')
if [ -n "$offer_id" ]; then
  curl -i -X POST -H "$auth" "$offers/$offer_id/accept"
fi
```

| Status | Code | When |
| --- | --- | --- |
| 401 | `UNAUTHORIZED` | Missing or invalid bearer token |
| 403 | `FORBIDDEN` | Wrong role, rider path or offer owner |
| 404 | `OFFER_NOT_FOUND` | Unknown offer ID on acceptance |
| 409 | `OFFER_EXPIRED` | Acceptance at or after the deadline |
| 409 | `OFFER_NOT_PENDING` | Already accepted, cancelled or no longer READY |
| 409 | `ASSIGNMENT_CONFLICT` | Offline rider, insufficient capacity or existing assignment |
| 422 | `VALIDATION_ERROR` | Invalid UUID, cursor or limit |

Run `make migrate-test` followed by `uv run --locked pytest -q tests/dispatch`
for the database and API tests. `make deploy-check` exercises the full local
HTTPS flow with an isolated database and a real worker.

### Capacity release and dispatch races

Pickup keeps the rider's slot occupied. Delivery sets `assignments.released_at`
once and keeps the assignment as history. Before pickup, cancellation invalidates
a pending offer or releases an active assignment. These changes share the order
status transaction. A rollback preserves the previous occupancy. Waiting jobs
can use the slot on their next scheduled search.

To reproduce contention, run the following against the isolated test database.

```sh
make migrate-test
uv run --locked pytest -v tests/dispatch/test_release.py
uv run --locked pytest -v tests/dispatch/test_races.py
```

The [race tests](tests/dispatch/test_races.py) use independent PostgreSQL
connections. They check `pg_blocking_pids` before releasing a lock, so the
requests overlap. In `test_two_workers_last_slot[2]`, a rider with capacity two
already has one assignment. Two workers see room for another order. The rider
lock serializes their writes, and the second worker rechecks availability
after the first commits. The tests count active assignments and live offers
inside the worker transactions and after acceptance. One job stays queued.

The other cases cover a single locked job, duplicate acceptance, cancellation
in both orders, expiry during reassignment and another order taking an expired
slot. If acceptance commits first, the restaurant can still cancel before
pickup. Both requests can succeed with zero slots occupied at the end.

## Live customer tracking

Run `make migrate` before restarting the API. Migration 013 adds the notification
triggers. Start `make run` and `make worker` in separate terminals. Use the
customer token that placed the order and the UUID returned at checkout.

```sh
curl -N -i "http://127.0.0.1:8000/api/orders/$ORDER_ID/track" \
  -H "Authorization: Bearer $CUSTOMER_TOKEN" \
  -H "Accept: text/event-stream"
```

`GET /api/orders/{id}/track` has no request body. Only the owning customer
can open the stream. A successful request returns HTTP 200 with
`Content-Type: text/event-stream`. The [tracking endpoint](src/backend/tracking/api.py)
sends a full `snapshot` first. Subsequent `update` events have the same JSON
fields. Replace the displayed state with each event. For example, a rider
moving towards drop-off might produce these frames.

```text
event: snapshot
data: {"order_id":"cf26e144-1a91-4314-ad04-71da58ce69fb","status":"PICKED_UP","rider_id":"596253be-7992-4e00-ba86-9806c2bf9bbc","location":{"lat":12.933,"lng":77.601},"location_at":"2026-12-26T10:30:00Z","eta_seconds":222}

event: update
data: {"order_id":"cf26e144-1a91-4314-ad04-71da58ce69fb","status":"PICKED_UP","rider_id":"596253be-7992-4e00-ba86-9806c2bf9bbc","location":{"lat":12.9328,"lng":77.601},"location_at":"2026-12-26T10:30:05Z","eta_seconds":217}

```

- `location_at` is the database receipt time. Coordinates are decimal degrees.
  `eta_seconds` is the estimated remaining travel time. An unknown value is `null`.
- Ignore `: ping` comments sent after 15 seconds of inactivity. At 60 seconds
  without a rider ping, an update clears location, location time and ETA.
- After a disconnect, repeat the GET with a valid bearer token. Each connection
  starts with current state. There is no event history or Last-Event-ID replay.
- The server closes the stream at token expiry or after emitting DELIVERED
  or CANCELLED. Stop reconnecting for a terminal order. For an expired token
  reconnect using a fresh token. Browser clients can use streaming `fetch`
  with an Authorization header. Keep tokens out of URLs.

| HTTP status before streaming | JSON error code |
| --- | --- |
| 401 | `UNAUTHORIZED` for missing, invalid or expired credentials |
| 403 | `FORBIDDEN` for a different customer or role |
| 404 | `ORDER_NOT_FOUND` for an unknown order |
| 422 | `VALIDATION_ERROR` for an invalid UUID |

Run `make deploy-check` to exercise the real route over local HTTPS with
two customers. It includes a full minute of rider silence. The check reads
each frame before triggering the next action so buffered streams fail.
Keep Nginx proxy buffering disabled as in [the local config](deploy/nginx.conf).

### Remaining travel time

`get_snapshot(conn, order_id, customer_id)` reads one customer's order, active
assignment and fresh location in one PostgreSQL statement. An unknown order
or mismatched owner returns no snapshot. The result includes `order_id`,
`status`, `rider_id`, `location` (lat/lng), `location_at` (database receipt time)
and `eta_seconds`.

| State | Remaining travel time |
| --- | --- |
| READY with a fresh assigned rider | Rider to restaurant plus restaurant to drop-off |
| PICKED_UP with a fresh assigned rider | Rider directly to drop-off |
| DELIVERED | 0 seconds |
| CANCELLED, unassigned, or missing a fresh position | Unknown (`null`) |

PostGIS measures each straight-line geography leg in metres. Divide the sum
by 5 m/s (18 km/h) and round up to whole seconds. A rider 1,106 metres from
drop-off after pickup has an ETA of 222 seconds. The estimate excludes road
detours, traffic and restaurant wait time. Reaching zero distance never marks
an order delivered. A ping at least 60 seconds old supplies neither a location
nor a travel estimate. Terminal orders hide the rider and location.

### Commit and isolation

Status history and assignment changes publish the order UUID. A successful
location write publishes the rider UUID. PostgreSQL sends these signals only
on commit. Rolled-back transactions produce no notifications.

One dedicated PostgreSQL connection listens per API process. While subscribers
exist, the listener looks up the rider's active orders after a ping commits.
That catches an assignment committed while the ping was in flight. Each order
has separate subscribers, even when two orders share a rider. The listener
uses a short pooled read for this lookup. It skips the query when idle.

Subscribe before reading the first snapshot. Clear the subscriber's signal
before each read so a concurrent change can wake it again. Rapid updates can
merge into one refresh. On listener reconnection, every subscriber refreshes
from current state. A silent rider crossing the freshness cutoff produces no
database write, so the stream rechecks freshness on a timer.

```sh
make migrate-test
uv run --locked pytest -q tests/tracking
```

## Order model and placement history

Migration 003 creates `orders` and `order_status_history`. The
[order endpoint](src/backend/orders/api.py) uses the model and placement
helper in [store.py](src/backend/orders/store.py).

A new order accepts the restaurant UUID, a total and drop-off coordinates.
This example shows the input to `NewOrder`.

```json
{
  "restaurant_id": "550e8400-e29b-41d4-a716-446655440000",
  "total": 1299,
  "dropoff": {"lat": 12.923, "lng": 77.601}
}
```

- Money uses positive integer minor units in one currency. For a currency with
  two decimal places, 1299 means 12.99. Payment amounts must use the same unit.
  The input model rejects floats, strings, booleans and values above 2^63 − 1.
- The API takes the customer ID from the verified token. PostgreSQL
  enforces the roles of both actors. It copies the restaurant's pickup location
  and stores the drop-off on the order, so restaurant edits preserve past trips.
- A new order starts in `PLACED`. A database trigger writes the first event
  with the customer ID and creation timestamp in the same transaction.
  The placement helper leaves commit or rollback to the caller.

### Create an order

Send `POST /api/orders` with a customer bearer token, the JSON body above and
one `Idempotency-Key` header. Choose 1–255 visible ASCII characters without
spaces. Use a fresh key for each checkout. The server derives the customer
from the token and sets the initial status.

A successful request returns `201 Created` with `Location: /api/orders/{id}`.
Follow that URL with a bearer token to read the current order.

```json
{"id":"cf26e144-1a91-4314-ad04-71da58ce69fb","status":"PLACED","total":1299}
```

Migration 004 stores the key per customer and saves the original response in
the same PostgreSQL transaction as the order and its first history entry.
If a response gets lost, retry with the same key and order. The API returns
the original `201`, body and location even if the order has since progressed.
A failed transaction leaves the key available for a retry.

| Status | Reason |
| --- | --- |
| 400 | Malformed JSON or duplicate key headers |
| 401 | Missing or invalid token |
| 403 | The actor is not a customer |
| 404 | No restaurant matches the ID |
| 409 | `IDEMPOTENCY_KEY_REUSED` because the same customer's key was used with different validated input |
| 422 | Missing or invalid key, invalid fields or extra fields |

Run `make migrate` and `TOMATO_EVAL_ENABLED=true make run` locally. In a second
terminal, run this from the repository root. It creates evaluation actors
and one order in the development database. For a disposable run use
`make deploy-check` instead.

```sh
uv run --locked python - <<'PY'
import httpx

with httpx.Client(base_url="http://127.0.0.1:8000") as client:
    actors = client.post("/api/eval/actors", json={
        "riders": 1, "restaurants": 1, "customers": 1,
        "near": {"lat": 12.97, "lng": 77.59}, "rider_capacity": 2,
    }).raise_for_status().json()
    headers = {
        "Authorization": f"Bearer {actors['customers'][0]['token']}",
        "Idempotency-Key": "checkout-123",
    }
    for total in (1299, 1299, 1300):
        response = client.post("/api/orders", headers=headers, json={
            "restaurant_id": actors["restaurants"][0]["id"],
            "total": total, "dropoff": {"lat": 12.923, "lng": 77.601},
        })
        print(response.status_code, response.headers.get("location"), response.json())
        if response.status_code == 201:
            location = response.headers["location"]

    auth = {"Authorization": headers["Authorization"]}
    current = client.get(location, headers=auth).raise_for_status()
    print(current.status_code, current.json())
PY
```

Expect two `201` responses with the same order ID and location, then
`409 IDEMPOTENCY_KEY_REUSED`. The final GET returns `200` with that order.

### Read an order

Send `GET /api/orders/{id}` with the order UUID and an `Authorization: Bearer <token>`
header. Use the `Location` from a successful checkout as in the example above.
The GET requires no body or idempotency key. The customer who placed the order,
the restaurant receiving it and admins can read it. Riders have no read access
yet. The API checks ownership against the stored order.

A successful read returns `200 OK` and the current order summary. The total
uses the same integer minor units as the creation request.

```json
{"id":"cf26e144-1a91-4314-ad04-71da58ce69fb","status":"PLACED","total":1299}
```

| Status | Error code | Reason |
| --- | --- | --- |
| 401 | `UNAUTHORIZED` | Missing, invalid or expired bearer token |
| 403 | `FORBIDDEN` | Unrelated customer or restaurant, or a rider |
| 404 | `ORDER_NOT_FOUND` | Unknown order UUID for an eligible role |
| 422 | `VALIDATION_ERROR` | Invalid UUID in the path |

If a successful POST response gets lost, resend the original checkout with
its original key. The replay gives you the creation response and `Location`.
GET that URL for the latest status. Repeated reads preserve the order and
status history.

Run `make migrate-test`, then
`uv run --locked pytest -q tests/orders/test_order_creation.py tests/orders/test_order_retrieval.py`
to check both endpoints.

### Order transition rules

Send `POST /api/orders/{id}/status` with the order UUID, a bearer token and
a JSON object containing only `status`. For a paid PLACED order, use its
restaurant's token to submit `{"status":"ACCEPTED"}`. A successful change
returns `200 OK` with the updated order.

```json
{"id":"cf26e144-1a91-4314-ad04-71da58ce69fb","status":"ACCEPTED","total":1299}
```

Run `make deploy-check` for a disposable checkout, signed payment and status
changes through READY. To try one change locally with a paid order, use the
restaurant token from the evaluation hook in Swagger or in this Bash example.

```bash
read -r -p "Paid order UUID: " order_id
read -r -s -p "Restaurant token: " token
echo
curl -i "http://127.0.0.1:8000/api/orders/$order_id/status" \
  -H "Authorization: Bearer $token" -H "Content-Type: application/json" \
  -d '{"status":"ACCEPTED"}'
unset token
```

The API locks the order before checking the [rules](src/backend/orders/transitions.py).
It reads payment and assignment records from PostgreSQL. Each successful
update and its history event share a timestamp and commit together.

| From | To | Who can perform the change |
| --- | --- | --- |
| PLACED | ACCEPTED | The order's restaurant after successful payment |
| ACCEPTED | READY | The order's restaurant |
| READY | PICKED_UP | The assigned rider |
| PICKED_UP | DELIVERED | The assigned rider |
| PLACED | CANCELLED | The order's customer, its restaurant or an admin |
| ACCEPTED or READY | CANCELLED | The order's restaurant or an admin |

All other changes, including repeats, are invalid. DELIVERED and CANCELLED
are terminal. Migration 006 stores one rider assignment per order. The
[accept endpoint](#accept-an-offer) writes the assignment before pickup.

| Status | Reason |
| --- | --- |
| 400 | Malformed JSON |
| 401 | Missing or invalid bearer token |
| 403 | Wrong role, owner or rider, or no active assignment |
| 404 | Unknown order |
| 409 | Illegal or repeated transition, or payment required before acceptance |
| 422 | Invalid UUID, missing or unknown status, or extra fields |

Run `uv run --locked pytest -q tests/orders/test_order_transitions.py` for the matrix.
Run `make migrate-test` then `uv run --locked pytest -q tests/orders/test_order_status.py`
for the endpoint, including concurrency and rollback.

### Cancellation and dispatch

Send `{"status":"CANCELLED"}` to the same status endpoint with an authorized
bearer token. The order's customer can cancel while PLACED. Its restaurant
or an admin can cancel before pickup. Cancellation records the actor, releases
any active assignment, cancels any pending offer and removes the dispatch job
in one transaction.
The payment record stays intact. Refunds are outside this MVP. Repeating a
successful cancellation returns `409 INVALID_TRANSITION`.

Setting `{"status":"READY"}` writes the new status, history and one immediately
due PostgreSQL job in the same transaction. The job starts at zero attempts.
A repeated READY returns 409 and leaves the job unchanged. Pickup also clears
any remaining job. The HTTP handler never chooses a rider. The
[worker](#dispatch-worker) checks nearby candidates asynchronously.

Migration 007 also queues existing READY orders without an active assignment.
Run `make migrate` before starting the updated API. Run these checks against the disposable database.

```sh
make migrate-test
uv run --locked pytest -q tests/orders/test_order_cancellation.py tests/dispatch/test_dispatch_queue.py
```

### Verify concurrent checkout retries

Run the four PostgreSQL race tests against the disposable test database.

```sh
make migrate-test
uv run --locked pytest -v tests/orders/test_order_creation.py -k concurrent
```

The HTTPX requests run through FastAPI in one process. The tests hold a real
order insert open until PostgreSQL reports the expected number of distinct
sessions waiting on that transaction in `pg_locks`. The wait has a five-second
deadline. Each test also queries the committed orders, history and keys
from another connection.

| Concurrent requests | Expected result |
| --- | --- |
| Six identical checkouts | Six 201 responses with one order ID, one location, one PLACED event and one saved result |
| Two totals on the same key | One 201 for the winning total and one 409 |
| Two customers each sending the same key twice | Two separate orders, one per customer, each with its own matching retry |
| First writer fails after inserting the order | One simulated 500, one successful 201 and a matching replay |

Run the file without `-k concurrent` to include the missing-key, validation,
authorization and sequential replay cases.

### Verify placement without keeping test data

Run `make migrate`, then paste the following block into a WSL terminal from the
repository root. It creates two temporary actor records and a single order,
displays the joined result, then rolls back all three records and the event.

```sh
docker compose exec -T db psql -X -U tomato -d tomato -v ON_ERROR_STOP=1 <<'SQL'
BEGIN;
INSERT INTO actors (role) VALUES ('customer') RETURNING id AS customer_id \gset
INSERT INTO actors (role, lat, lng)
VALUES ('restaurant', 12.97, 77.59) RETURNING id AS restaurant_id \gset

INSERT INTO orders (customer_id, restaurant_id, total, dropoff_lat, dropoff_lng)
VALUES (:'customer_id', :'restaurant_id', 1299, 12.923, 77.601)
RETURNING id AS order_id \gset

SELECT o.status, o.total, ST_AsText(o.pickup) AS pickup,
       ST_AsText(o.dropoff) AS dropoff, h.status AS first_event,
       h.actor_id = o.customer_id AS placed_by_customer
FROM orders o JOIN order_status_history h ON h.order_id = o.id
WHERE o.id = :'order_id';
ROLLBACK;
SQL
```

Expect one row with status and first event both `PLACED`, total `1299`,
`placed_by_customer` equal to `t`, and the two points in longitude-latitude
order. The last line is `ROLLBACK`. For the automated checks, run
`make migrate-test` then `uv run --locked pytest -q tests/orders/test_orders.py`.

## Signed payment webhook

`POST /api/payments/webhook` takes JSON and one `X-Signature` header. The
provider signs `<Unix seconds>.<exact body bytes>` with HMAC-SHA256. Send the
hex digest as `t=<Unix seconds>,v1=<digest>`. No bearer token or extra
idempotency header is required. Set `TOMATO_WEBHOOK_SECRET` to the provider
key. The isolated Docker rehearsal uses the brief's public evaluation key
`whsec_aiopen_r2_test`. Use a separate private value for development.
`TOMATO_WEBHOOK_TOLERANCE_SECONDS` defaults to 300 in either direction.

Send `payment.succeeded` with a unique event ID (1–255 visible ASCII characters
without spaces), an order UUID and the exact total in integer minor units.
The first success records the payment and returns `200 {"received":true}`.
The order stays `PLACED` until the restaurant accepts it.

| Status | Reason |
| --- | --- |
| 400 | Malformed JSON |
| 401 | Missing, duplicate, invalid or expired signature |
| 404 | Unknown order |
| 409 | Duplicate event or payment, different amount, or order no longer PLACED |
| 422 | Unsupported event type or invalid fields |
| 503 | Webhook secret missing from the server |

For a disposable end-to-end test run `make deploy-check`. To pay a fresh
1299-unit order from the checkout example with your local server running,
use the same `.env` as the server and run this from the repository root.

```bash
read -r -p "Order UUID: " order_id
uv run --locked --env-file .env python - "$order_id" <<'PY'
import hmac, json, os, sys, time, uuid
import httpx

raw = json.dumps({
    "id": str(uuid.uuid4()), "type": "payment.succeeded",
    "data": {"order_id": sys.argv[1], "amount": 1299},
}).encode()
t = int(time.time())
key = os.environ["TOMATO_WEBHOOK_SECRET"].encode()
mac = hmac.digest(key, f"{t}.".encode() + raw, "sha256").hex()
headers = {"Content-Type": "application/json", "X-Signature": f"t={t},v1={mac}"}
for body in (raw + b" ", raw, raw):
    r = httpx.post("http://127.0.0.1:8000/api/payments/webhook",
                   headers=headers, content=body)
    print(r.status_code, r.json())
PY
```

Expect `401` for the altered body, `200` for the signed body and `409` for
the replay. Run `make migrate-test` then `uv run --locked pytest -q tests/payments`
for the signature, validation and concurrent delivery cases.
