.PHONY: run lint fix format check test

run:
	uv run uvicorn backend.main:app --reload

lint:
	uv run ruff check .

fix:
	uv run ruff check . --fix

format:
	uv run ruff format .

check:
	uv run ruff check .
	uv run ruff format --check .

test:
	uv run pytest
