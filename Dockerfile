FROM python:3.12-slim-bookworm
COPY --from=ghcr.io/astral-sh/uv:0.12.5 /uv /usr/local/bin/uv

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY src/ src/
RUN uv sync --locked --no-dev --no-editable --no-cache

# Render Free runs migrations at startup, before the API and worker.
COPY --from=ghcr.io/amacneil/dbmate:2.28.0 /usr/local/bin/dbmate /usr/local/bin/dbmate
COPY migrations/ db/migrations/
COPY deploy/render.py deploy/render.py

ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
USER 10001:10001
CMD ["sh", "-c", "exec uvicorn backend.main:app --no-access-log --host 0.0.0.0 --port ${PORT:-8000}"]
