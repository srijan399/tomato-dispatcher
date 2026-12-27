#!/bin/sh
set -eu
export DEMO_PORT="${DEMO_PORT:-8010}"
case "$DEMO_PORT" in
    *[!0-9]*|'') echo "DEMO_PORT must be a number" >&2; exit 1 ;;
esac
if ! [ "$DEMO_PORT" -ge 1 ] || ! [ "$DEMO_PORT" -le 65535 ]; then
    echo "DEMO_PORT must be between 1 and 65535" >&2
    exit 1
fi
url="http://127.0.0.1:$DEMO_PORT/demo/"
if curl --noproxy '*' -fs --max-time 2 "$url" | grep -q '<title>Tomato Live'; then
    echo "Demo already running. Open $url"
    exit 0
fi
if ss -H -ltn "sport = :$DEMO_PORT" | grep -q .; then
    echo "Port $DEMO_PORT is busy. Choose another port with make demo DEMO_PORT=<free-port>" >&2
    exit 1
fi

# Private, disposable Compose project. Leave development and test databases alone.
export COMPOSE_PROJECT_NAME="tomato-demo-$$" TOMATO_TEST_DB_PORT=0
export POSTGRES_PASSWORD="$(openssl rand -hex 24)" TOMATO_DB_PASSWORD="$(openssl rand -hex 24)"
export TOMATO_JWT_SECRET="$(openssl rand -hex 32)" TOMATO_WEBHOOK_SECRET="$(openssl rand -hex 32)"
trap 'exit 130' INT TERM
trap 'docker compose --profile test down --timeout 3' EXIT
make migrate-test
address=$(docker compose --profile test port db-test 5432)
export TOMATO_DB_HOST=127.0.0.1 TOMATO_DB_PORT="${address##*:}" TOMATO_DB_NAME=tomato_test
echo "Open $url"
TOMATO_TEST_DB_PORT="$TOMATO_DB_PORT" uv run --locked python -m demo.app
