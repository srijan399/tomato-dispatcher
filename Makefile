.PHONY: run worker lint fix format check test

run:
	uv run uvicorn backend.main:app --reload --no-access-log

worker:
	uv run --locked python -m backend.dispatch.worker

lint:
	uv run --locked ruff check .

fix:
	uv run --locked ruff check . --fix

format:
	uv run --locked ruff format .

check:
	uv run --locked ruff check .
	uv run --locked ruff format --check .

test: migrate-test
	uv run --locked pytest

.PHONY: db-up db-test-up db-down db-check db-test-check

db-up:
	docker compose up -d --wait db

db-test-up:
	docker compose --profile test up -d --wait db-test

db-down:
	docker compose --profile test down

# Authenticate over TCP, using the container's local application credentials.
check-db = docker compose --profile test exec -T $(1) sh -c \
	'PGPASSWORD="$$TOMATO_DB_PASSWORD" exec psql -X -w -h 127.0.0.1 -U tomato -d "$$POSTGRES_DB" -v expected_db=$(2)' < docker/check.sql

db-check:
	$(call check-db,db,tomato)

db-test-check:
	$(call check-db,db-test,tomato_test)

.PHONY: migrate migrate-test

dbmate = docker compose --profile test run --rm dbmate --url

migrate: db-up
	$(dbmate) postgres://tomato@db:5432/tomato?sslmode=disable migrate

migrate-test: db-test-up
	$(dbmate) postgres://tomato@db-test:5432/tomato_test?sslmode=disable migrate

.PHONY: deploy-check

deploy-check:
	docker build -t tomato-dispatcher:local .
	uv run --locked python deploy/check.py

.PHONY: groq-check

groq-check:
	uv run --locked --env-file .env docker run --rm -i -e GROQ_API_KEY tomato-dispatcher:local python - < deploy/groq_check.py

.PHONY: demo
demo:
	sh demo/run.sh

.PHONY: load-test load-smoke simulate recovery-test
load-test load-smoke simulate recovery-test:
	sh load/run.sh $@
