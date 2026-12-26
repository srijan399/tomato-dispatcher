# Tomato Live

FastAPI backend for order dispatch and live delivery tracking.

## Local databases

Run these commands from the repository root in Linux or WSL. Install Docker
with Compose v2 or later, Make and OpenSSL. For Docker Desktop, start the
engine and enable integration with your WSL distribution.

On a **fresh checkout**, generate local credentials once. This command leaves
a nonempty `.env` untouched. If you already have settings there, add any missing
values from `.env.example`. Generate the signing secret separately with
`openssl rand -hex 32`.

```sh
if [ ! -s .env ]; then
    (umask 077
     printf 'POSTGRES_PASSWORD=%s\n' "$(openssl rand -hex 24)"
     printf 'TOMATO_DB_PASSWORD=%s\n' "$(openssl rand -hex 24)"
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
For configuration tests alone, run `uv run --locked pytest tests/test_config.py`.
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
+0.00s data: tomato_test PostGIS 3.5.2 migration 002
+1.01s data: tomato_test PostGIS 3.5.2 migration 002
+2.01s data: tomato_test PostGIS 3.5.2 migration 002
PASS: worker, migrated PostGIS and incremental SSE over HTTPS
```

A separate probe process sends a PostgreSQL notification every second.
The check reads three events through Nginx on a random loopback port and
fails if they arrive together. Only the rehearsal mounts the probe code.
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
confirms network reachability only and exits with an error. Verify model tool
calling separately when implementing support. Keep the real key out of Git.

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

For known client failures, raise `APIError` from `backend.errors` with a
4xx status, stable code and safe public message. Never include credentials,
raw input or exception text. Run `make migrate-test` followed by
`uv run --locked pytest -q tests/test_errors.py` to exercise the full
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
The helpers in `src/backend/actors.py` use the caller's database transaction.

```sh
make migrate
docker compose exec db psql -U tomato -d tomato -c '\d actors'
make migrate-test
uv run --locked pytest -q tests/test_middleware.py tests/test_actors.py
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
