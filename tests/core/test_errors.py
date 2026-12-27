import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel, Field, field_validator

from backend.core.errors import APIError

pytestmark = pytest.mark.anyio


class Item(BaseModel):
    quantity: int = Field(gt=0)


class Payload(BaseModel):
    email: str
    items: list[Item]

    @field_validator("email")
    @classmethod
    def reject_invalid_email(cls, value):
        if "@" not in value:
            raise ValueError(f"Invalid private input: {value}")
        return value


@pytest.fixture
def validation_route(app):
    @app.post("/probe")
    async def validate(body: Payload, limit: int = 1):
        return body


def check_error(response, status, code):
    assert response.status_code == status
    assert response.headers["content-type"] == "application/json"
    body = response.json()
    assert set(body) == {"error"}
    error = body["error"]
    assert set(error) == {"code", "message", "details"}
    assert error["code"] == code
    assert error["message"]
    assert isinstance(error["details"], list)
    return error


async def test_malformed_json(client, validation_route):
    response = await client.post(
        "/probe",
        content='{"email": "private"',
        headers={"Content-Type": "application/json"},
    )
    error = check_error(response, 400, "MALFORMED_JSON")
    assert error["details"] == []
    assert "private" not in response.text


async def test_all_validation_errors(client, validation_route):
    response = await client.post(
        "/probe?limit=bad", json={"items": [{"quantity": 0}, {}]}
    )
    error = check_error(response, 422, "VALIDATION_ERROR")
    assert error["message"] == "Request validation failed"
    assert len(error["details"]) == 4
    assert {detail["field"] for detail in error["details"]} == {
        "query.limit",
        "email",
        "items.0.quantity",
        "items.1.quantity",
    }
    for detail in error["details"]:
        assert set(detail) == {"field", "message"}
        assert detail["message"]


async def test_validator_cannot_echo_private_data(client, validation_route):
    response = await client.post("/probe", json={"email": "secret", "items": []})
    error = check_error(response, 422, "VALIDATION_ERROR")
    assert error["details"][0]["field"] == "email"
    assert "secret" not in response.text
    assert "private input" not in response.text


async def test_missing_body(client, validation_route):
    error = check_error(await client.post("/probe"), 422, "VALIDATION_ERROR")
    assert error["details"] == [{"field": "body", "message": "Field required"}]


async def test_route_not_found(client):
    error = check_error(await client.get("/missing"), 404, "NOT_FOUND")
    assert error["details"] == []


async def test_wrong_method_preserves_allow(client):
    response = await client.post("/")
    check_error(response, 405, "METHOD_NOT_ALLOWED")
    assert "GET" in response.headers["allow"]


@pytest.mark.parametrize(
    ("status", "code", "header", "value"),
    [
        (401, "UNAUTHORIZED", "WWW-Authenticate", "Bearer"),
        (429, "TOO_MANY_REQUESTS", "Retry-After", "30"),
        (503, "SERVICE_UNAVAILABLE", "Retry-After", "5"),
    ],
)
async def test_http_errors_keep_headers(app, client, status, code, header, value):
    @app.get("/probe")
    async def fail():
        raise HTTPException(
            status, detail="private diagnostic", headers={header: value}
        )

    response = await client.get("/probe")
    check_error(response, status, code)
    assert response.headers[header] == value
    assert "private" not in response.text


async def test_domain_conflict(app, client):
    @app.get("/probe")
    async def conflict():
        raise APIError(409, "OFFER_EXPIRED", "The offer has expired")

    error = check_error(await client.get("/probe"), 409, "OFFER_EXPIRED")
    assert error["message"] == "The offer has expired"
    assert error["details"] == []


@pytest.mark.parametrize("invalid_response", [False, True])
async def test_unexpected_error_is_sanitized(app, invalid_response):
    @app.get("/probe", response_model=int)
    async def fail():
        if invalid_response:
            return "private diagnostic"
        raise RuntimeError("private diagnostic")

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/probe")
    error = check_error(response, 500, "INTERNAL_SERVER_ERROR")
    assert error["details"] == []
    assert "private" not in response.text
    assert "Traceback" not in response.text


async def test_openapi_documents_shared_error(client, validation_route):
    schema = (await client.get("/openapi.json")).json()
    responses = schema["paths"]["/probe"]["post"]["responses"]
    for status in ("4XX", "5XX"):
        assert responses[status]["content"]["application/json"]["schema"] == {
            "$ref": "#/components/schemas/ErrorResponse"
        }
    assert "HTTPValidationError" not in schema["components"]["schemas"]


async def test_private_headers_do_not_override_json(app, client):
    @app.get("/probe")
    async def fail():
        raise HTTPException(
            403, headers={"Authorization": "private", "Content-Type": "text/html"}
        )

    response = await client.get("/probe")
    check_error(response, 403, "FORBIDDEN")
    assert "authorization" not in response.headers


async def test_exception_cannot_signal_success(app, client):
    @app.get("/probe")
    async def fail():
        raise HTTPException(200, detail="internal mistake")

    response = await client.get("/probe")
    check_error(response, 500, "INTERNAL_SERVER_ERROR")
