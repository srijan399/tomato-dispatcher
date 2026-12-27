import pytest
from psycopg import OperationalError

pytestmark = pytest.mark.anyio


async def test_health(client):
    response = await client.get("/")
    assert response.status_code == 200
    assert response.json() == {"message": "API running"}


async def test_openapi_and_docs(client):
    schema = await client.get("/openapi.json")
    assert schema.status_code == 200
    assert "get" in schema.json()["paths"]["/"]

    docs = await client.get("/docs")
    assert docs.status_code == 200
    assert "/openapi.json" in docs.text


async def test_database_health(client):
    response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-request-id"]


@pytest.mark.parametrize("failure", [OperationalError, TimeoutError])
async def test_health_outage(client, app, monkeypatch, failure):
    def unavailable():
        raise failure("private connection details")

    monkeypatch.setattr(app.state.pool, "connection", unavailable)
    response = await client.get("/health")
    assert response.status_code == 503
    assert response.json() == {
        "error": {
            "code": "SERVICE_UNAVAILABLE",
            "message": "Service Unavailable",
            "details": [],
        }
    }
