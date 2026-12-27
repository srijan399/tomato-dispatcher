import pytest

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
