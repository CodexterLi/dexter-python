"""
Exception handling module

Defines custom exception classes and global exception handlers.
Every failure leaves the API in the same shape, Google's API error model
(AIP-193), shared with the Go backends and the frontends:

{
    "error": {
        "code": 404,                 # HTTP status code, the same as the status line
        "message": "User not found", # for developers, in English
        "status": "NOT_FOUND",       # canonical status (google.rpc.Code name)
        "details": [                 # always one ErrorInfo; clients branch on its reason
            {"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "NOT_FOUND", "domain": "dexter"}
        ]
    }
}
"""

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from loguru import logger
from pydantic import ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.errors import ErrorReason
from app.core.request_id import REQUEST_ID_HEADER
from app.core.responses import error

# ============ Custom exception classes ============


class APIException(Exception):
    """Base API exception class.

    `reason` is the stable name of the cause (app.core.errors.ErrorReason); the
    canonical status and the HTTP status follow from it. `message` tells a
    developer what went wrong in this instance; a subclass keeps the reason and
    varies the message.
    """

    def __init__(
        self,
        message: str,
        reason: ErrorReason = ErrorReason.INTERNAL_ERROR,
        headers: dict[str, str] | None = None,
    ):
        self.message = message
        self.reason = reason
        self.headers = headers
        super().__init__(message)

    @property
    def status_code(self) -> int:
        """The HTTP status code the exception is answered with."""
        return self.reason.http_status


class BadRequestException(APIException):
    """Bad request exception (400, INVALID_REQUEST)"""

    def __init__(self, message: str = "Bad request"):
        super().__init__(message=message, reason=ErrorReason.INVALID_REQUEST)


class UnauthorizedException(APIException):
    """Unauthorized exception (401, UNAUTHENTICATED unless a more specific reason is given)"""

    def __init__(self, message: str = "Unauthorized", reason: ErrorReason = ErrorReason.UNAUTHENTICATED):
        super().__init__(message=message, reason=reason, headers={"WWW-Authenticate": "Bearer"})


class ForbiddenException(APIException):
    """Forbidden exception (403, PERMISSION_DENIED unless a more specific reason is given)"""

    def __init__(self, message: str = "Forbidden", reason: ErrorReason = ErrorReason.PERMISSION_DENIED):
        super().__init__(message=message, reason=reason)


class NotFoundException(APIException):
    """Resource not found exception (404, NOT_FOUND)"""

    def __init__(self, message: str = "Not found"):
        super().__init__(message=message, reason=ErrorReason.NOT_FOUND)


class ConflictException(APIException):
    """Resource conflict exception (409, ALREADY_EXISTS)"""

    def __init__(self, message: str = "Conflict"):
        super().__init__(message=message, reason=ErrorReason.ALREADY_EXISTS)


class TooManyRequestsException(APIException):
    """Rate limit exceeded (429, RATE_LIMIT_EXCEEDED); `retry_after` is how many seconds the client should wait."""

    def __init__(self, retry_after: int, message: str = "Too many requests, retry later"):
        super().__init__(
            message=message,
            reason=ErrorReason.RATE_LIMIT_EXCEEDED,
            headers={"Retry-After": str(retry_after)},
        )


# ============ Exception handlers ============
# Starlette types every handler as taking an Exception; each one below is registered
# for one exception class only, which its first line states for the type checker.


async def api_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Handle custom API exceptions"""
    assert isinstance(exc, APIException)
    return error(exc.message, reason=exc.reason, headers=exc.headers)


async def http_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Handle HTTPException, including the framework's own 404 / 405 responses.

    Such an error only has an HTTP status: the canonical status and the reason are
    derived from it (see app.core.responses.error).
    """
    assert isinstance(exc, StarletteHTTPException)
    message = exc.detail if isinstance(exc.detail, str) else ""
    return error(message, status_code=exc.status_code, headers=exc.headers)


def _validation_message(exc: RequestValidationError | ValidationError) -> str:
    """Flatten validation errors into one readable line: "body.name: Field required; ..." """
    parts = []
    for item in exc.errors():
        field = ".".join(str(loc) for loc in item.get("loc", []))
        message = item.get("msg", "Validation error")
        parts.append(f"{field}: {message}" if field else message)
    return "; ".join(parts) or "Bad request"


def _invalid_request(exc: RequestValidationError | ValidationError) -> JSONResponse:
    """Answer a request that failed validation.

    The shared contract (docs/api/contract.yaml) fixes this response across the
    backends: 400 with the INVALID_REQUEST reason and the offending fields in
    `message`, as the Go backends do. FastAPI's own default would be 422.
    """
    return error(_validation_message(exc), reason=ErrorReason.INVALID_REQUEST)


async def validation_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Handle request validation errors"""
    assert isinstance(exc, RequestValidationError)
    return _invalid_request(exc)


async def pydantic_validation_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Handle Pydantic validation errors"""
    assert isinstance(exc, ValidationError)
    return _invalid_request(exc)


async def internal_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Handle uncaught internal exceptions.

    Never echoes the exception: the answer is INTERNAL / INTERNAL_ERROR with a
    generic message, as the Go backends give for non-application errors.

    This handler runs outside the middleware stack, so it logs the failure with the
    request and trace IDs and sets the X-Request-ID header itself.
    """
    request_id = getattr(request.state, "request_id", "")
    trace_id = getattr(request.state, "trace_id", "")
    span_id = getattr(request.state, "span_id", "")
    logger.bind(request_id=request_id or "-", trace_id=trace_id or "-", span_id=span_id or "-").opt(
        exception=exc
    ).error("Unhandled exception: {} {}", request.method, request.url.path)
    return error(
        "Internal server error",
        reason=ErrorReason.INTERNAL_ERROR,
        headers={REQUEST_ID_HEADER: request_id} if request_id else None,
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Install every handler above, so each failure leaves the app in the shared error shape."""
    app.add_exception_handler(APIException, api_exception_handler)
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    app.add_exception_handler(ValidationError, pydantic_validation_exception_handler)
    app.add_exception_handler(Exception, internal_exception_handler)
