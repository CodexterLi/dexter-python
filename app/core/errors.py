"""
Error model of the API, the one the frontends rely on (Google's AIP-193).

Every error response names a canonical status (a google.rpc.Code name, the same
set gRPC uses) and a reason: the stable, machine-readable name of the specific
cause. Clients branch and key their translations on the reason, so a reason is
never renamed or reused once it has been released. The HTTP status code follows
from the canonical status.

The generic reasons are pinned by docs/api/contract.yaml (x-contract.errors);
tests/test_shared_contract.py checks they agree.
"""

import re
from enum import StrEnum
from http import HTTPStatus

# The system the reasons belong to; sent as ErrorInfo.domain.
ERROR_DOMAIN = "dexter"

# The "@type" of the ErrorInfo detail every error response carries.
ERROR_INFO_TYPE = "type.googleapis.com/google.rpc.ErrorInfo"


class Status(StrEnum):
    """Canonical status of an error (google.rpc.Code name)."""

    INVALID_ARGUMENT = "INVALID_ARGUMENT"
    UNAUTHENTICATED = "UNAUTHENTICATED"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    NOT_FOUND = "NOT_FOUND"
    ALREADY_EXISTS = "ALREADY_EXISTS"
    RESOURCE_EXHAUSTED = "RESOURCE_EXHAUSTED"
    INTERNAL = "INTERNAL"
    # Only reached through an HTTP status a framework or proxy-facing error carries.
    UNIMPLEMENTED = "UNIMPLEMENTED"
    UNAVAILABLE = "UNAVAILABLE"
    DEADLINE_EXCEEDED = "DEADLINE_EXCEEDED"

    @property
    def http_status(self) -> int:
        """The HTTP status code the status is answered with (Google's mapping)."""
        return int(_HTTP_BY_STATUS[self])


_HTTP_BY_STATUS: dict[Status, int] = {
    Status.INVALID_ARGUMENT: HTTPStatus.BAD_REQUEST,
    Status.UNAUTHENTICATED: HTTPStatus.UNAUTHORIZED,
    Status.PERMISSION_DENIED: HTTPStatus.FORBIDDEN,
    Status.NOT_FOUND: HTTPStatus.NOT_FOUND,
    Status.ALREADY_EXISTS: HTTPStatus.CONFLICT,
    Status.RESOURCE_EXHAUSTED: HTTPStatus.TOO_MANY_REQUESTS,
    Status.INTERNAL: HTTPStatus.INTERNAL_SERVER_ERROR,
    Status.UNIMPLEMENTED: HTTPStatus.NOT_IMPLEMENTED,
    Status.UNAVAILABLE: HTTPStatus.SERVICE_UNAVAILABLE,
    Status.DEADLINE_EXCEEDED: HTTPStatus.GATEWAY_TIMEOUT,
}


class ErrorReason(StrEnum):
    """Why a request failed: the stable name clients branch and key translations on.

    UPPER_SNAKE_CASE, unique, and part of the API: add reasons freely, never
    rename or reuse one (tests/test_api_contract.py enforces the format).
    """

    # Generic reasons, pinned by the API contract (docs/api/contract.yaml, x-contract.errors).
    INVALID_REQUEST = "INVALID_REQUEST"
    UNAUTHENTICATED = "UNAUTHENTICATED"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    NOT_FOUND = "NOT_FOUND"
    ALREADY_EXISTS = "ALREADY_EXISTS"
    RATE_LIMIT_EXCEEDED = "RATE_LIMIT_EXCEEDED"
    INTERNAL_ERROR = "INTERNAL_ERROR"

    # The reasons below are named as in dexter-go's catalog (pkg/core/errors/codes.go).  # scaffold-only
    # Users.
    USER_INACTIVE = "USER_INACTIVE"

    # Authentication.
    INVALID_CREDENTIALS = "INVALID_CREDENTIALS"
    INVALID_TOKEN = "INVALID_TOKEN"

    @property
    def status(self) -> Status:
        """The canonical status the reason is answered with."""
        return _STATUS_BY_REASON[self]

    @property
    def http_status(self) -> int:
        """The HTTP status code the reason is answered with."""
        return self.status.http_status


# The generic reasons, pinned by docs/api/contract.yaml (x-contract.errors).
SHARED_REASONS: frozenset[ErrorReason] = frozenset(
    {
        ErrorReason.INVALID_REQUEST,
        ErrorReason.UNAUTHENTICATED,
        ErrorReason.PERMISSION_DENIED,
        ErrorReason.NOT_FOUND,
        ErrorReason.ALREADY_EXISTS,
        ErrorReason.RATE_LIMIT_EXCEEDED,
        ErrorReason.INTERNAL_ERROR,
    }
)

_STATUS_BY_REASON: dict[ErrorReason, Status] = {
    ErrorReason.INVALID_REQUEST: Status.INVALID_ARGUMENT,
    ErrorReason.UNAUTHENTICATED: Status.UNAUTHENTICATED,
    ErrorReason.PERMISSION_DENIED: Status.PERMISSION_DENIED,
    ErrorReason.NOT_FOUND: Status.NOT_FOUND,
    ErrorReason.ALREADY_EXISTS: Status.ALREADY_EXISTS,
    ErrorReason.RATE_LIMIT_EXCEEDED: Status.RESOURCE_EXHAUSTED,
    ErrorReason.INTERNAL_ERROR: Status.INTERNAL,
    ErrorReason.USER_INACTIVE: Status.PERMISSION_DENIED,
    ErrorReason.INVALID_CREDENTIALS: Status.UNAUTHENTICATED,
    ErrorReason.INVALID_TOKEN: Status.UNAUTHENTICATED,
}

# The generic reason of each HTTP status that has one.
_REASON_BY_HTTP: dict[int, ErrorReason] = {
    HTTPStatus.BAD_REQUEST: ErrorReason.INVALID_REQUEST,
    HTTPStatus.UNAUTHORIZED: ErrorReason.UNAUTHENTICATED,
    HTTPStatus.FORBIDDEN: ErrorReason.PERMISSION_DENIED,
    HTTPStatus.NOT_FOUND: ErrorReason.NOT_FOUND,
    HTTPStatus.CONFLICT: ErrorReason.ALREADY_EXISTS,
    HTTPStatus.TOO_MANY_REQUESTS: ErrorReason.RATE_LIMIT_EXCEEDED,
    HTTPStatus.INTERNAL_SERVER_ERROR: ErrorReason.INTERNAL_ERROR,
}

_STATUS_BY_HTTP: dict[int, Status] = {http: status for status, http in _HTTP_BY_STATUS.items()}

_NOT_ALPHANUMERIC = re.compile(r"[^A-Z0-9]+")


def status_for_http(status_code: int) -> Status:
    """Return the canonical status of an error that only has an HTTP status.

    Statuses outside Google's mapping fall back to INVALID_ARGUMENT for client
    errors and INTERNAL for everything else.
    """
    status = _STATUS_BY_HTTP.get(status_code)
    if status is not None:
        return status
    return Status.INVALID_ARGUMENT if HTTPStatus.BAD_REQUEST <= status_code < 500 else Status.INTERNAL


def reason_for_http(status_code: int) -> str:
    """Return the reason of an error that only has an HTTP status.

    The generic reason where the status has one; otherwise the status phrase in
    UPPER_SNAKE_CASE, e.g. METHOD_NOT_ALLOWED for 405.
    """
    reason = _REASON_BY_HTTP.get(status_code)
    if reason is not None:
        return reason.value
    try:
        phrase = HTTPStatus(status_code).phrase
    except ValueError:
        return f"HTTP_{status_code}"
    return _NOT_ALPHANUMERIC.sub("_", phrase.upper()).strip("_")
