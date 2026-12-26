# Tomato Live

FastAPI backend for order dispatch and live delivery tracking.

## Local databases

Run these commands from the repository root in Linux or WSL. Install Docker
with Compose v2 or later, Make and OpenSSL. For Docker Desktop, start the
engine and enable integration with your WSL distribution.

On a **fresh checkout**, generate local credentials once. This command leaves
a nonempty `.env` untouched. If you already have settings there, add the two
missing password values yourself using separate runs of `openssl rand -hex 24`.

```sh
if [ ! -s .env ]; then
    (umask 077
     printf 'POSTGRES_PASSWORD=%s\n' "$(openssl rand -hex 24)"
     printf 'TOMATO_DB_PASSWORD=%s\n' "$(openssl rand -hex 24)") > .env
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
+0.00s data: tomato_test PostGIS 3.5.2 migration 001
+1.01s data: tomato_test PostGIS 3.5.2 migration 001
+2.01s data: tomato_test PostGIS 3.5.2 migration 001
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
