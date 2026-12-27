#!/bin/sh
set -eu

# A fresh RAM-backed database and random loopback ports for each run.
export COMPOSE_PROJECT_NAME="tomato-load-$$" TOMATO_TEST_DB_PORT=0
export POSTGRES_PASSWORD="$(openssl rand -hex 24)" TOMATO_DB_PASSWORD="$(openssl rand -hex 24)"
export TOMATO_JWT_SECRET="$(openssl rand -hex 32)" TOMATO_WEBHOOK_SECRET="$(openssl rand -hex 32)"
export TOMATO_EVAL_ENABLED=true TOMATO_DB_HOST=127.0.0.1 TOMATO_DB_NAME=tomato_test
trap 'exit 130' INT TERM
trap 'docker compose --profile test down --timeout 3' EXIT
make migrate-test
address=$(docker compose --profile test port db-test 5432)
export TOMATO_DB_PORT="${address##*:}"
TOMATO_TEST_DB_PORT="$TOMATO_DB_PORT" uv run --locked python -u -m load.run "$1"
