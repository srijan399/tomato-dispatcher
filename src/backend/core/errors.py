"""The public JSON error contract shared by all HTTP routes."""

from collections.abc import Mapping
from http import HTTPStatus
from json import JSONDecodeError

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException


class ErrorDetail(BaseModel):
    field: str
    message: str


class ErrorBody(BaseModel):
    code: str
    message: str
    details: list[ErrorDetail]


class ErrorResponse(BaseModel):
    error: ErrorBody


ERROR_RESPONSES = {
    "4XX": {
        "model": ErrorResponse,
        "description": (
            "Client error. Malformed JSON returns 400. Validation failures "
            "return 422 with all invalid fields. State conflicts return 409."
        ),
    },
    "5XX": {"model": ErrorResponse, "description": "Server or upstream error"},
}


class APIError(HTTPException):
    """A known client error. Supply only public, application-defined messages."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        details: list[ErrorDetail] | None = None,
        headers: dict[str, str] | None = None,
    ):
        if not 400 <= status_code < 500:
            raise ValueError("APIError requires a 4xx status code")
        super().__init__(status_code, message, headers)
        self.error = ErrorBody(code=code, message=message, details=details or [])


# Validator messages can include raw inputs or private exception text.
_VALIDATION_MESSAGES = {
    "missing": "Field required",
    "extra_forbidden": "Unexpected field",
    "int_parsing": "Expected an integer",
    "int_type": "Expected an integer",
    "float_parsing": "Expected a number",
    "float_type": "Expected a number",
    "string_type": "Expected a string",
    "bool_parsing": "Expected a boolean",
    "list_type": "Expected an array",
    "uuid_parsing": "Expected a UUID",
    "greater_than": "Value is too small",
    "greater_than_equal": "Value is too small",
    "less_than": "Value is too large",
    "less_than_equal": "Value is too large",
    "string_too_short": "String is too short",
    "string_too_long": "String is too long",
}


def _validation_detail(error: dict) -> ErrorDetail:
    location = error["loc"]
    if location[:1] == ("body",) and len(location) > 1:
        location = location[1:]
    return ErrorDetail(
        field=".".join(map(str, location)) or "body",
        message=_VALIDATION_MESSAGES.get(error["type"], "Invalid value"),
    )


_PUBLIC_HEADERS = {
    "allow",
    "www-authenticate",
    "retry-after",
    "ratelimit-limit",
    "ratelimit-remaining",
    "ratelimit-reset",
}


def error_response(
    status: int, error: ErrorBody, headers: Mapping[str, str] | None = None
) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content=ErrorResponse(error=error).model_dump(),
        headers={
            name: value
            for name, value in (headers or {}).items()
            if name.lower() in _PUBLIC_HEADERS
        },
    )


def _http_response(status_code: int, headers: Mapping[str, str] | None = None):
    # Framework exceptions may carry implementation details. Use the public status.
    if not 400 <= status_code < 600:
        status_code, headers = 500, None
    try:
        status = HTTPStatus(status_code)
        code, message = status.name, status.phrase
    except ValueError:
        code, message = f"HTTP_{status_code}", "Request failed"
    return error_response(
        status_code, ErrorBody(code=code, message=message, details=[]), headers
    )


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        if isinstance(exc.__cause__, JSONDecodeError):
            return error_response(
                400,
                ErrorBody(code="MALFORMED_JSON", message="Malformed JSON", details=[]),
            )
        return error_response(
            422,
            ErrorBody(
                code="VALIDATION_ERROR",
                message="Request validation failed",
                details=[_validation_detail(error) for error in exc.errors()],
            ),
        )

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        if isinstance(exc, APIError):
            return error_response(exc.status_code, exc.error, exc.headers)
        return _http_response(exc.status_code, exc.headers)

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, exc: Exception):
        return _http_response(500)
