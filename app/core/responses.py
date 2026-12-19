"""
Google-style API response format

Follows the Google JSON Style Guide: return data directly and rely on HTTP status codes
to convey the result.

Examples:
    # Success response (HTTP 200) - return data directly
    {
        "id": 1,
        "username": "admin",
        "email": "admin@example.com"
    }

    # Paginated list response (HTTP 200)
    {
        "list": [...],
        "total": 100,
        "page": 1,
        "page_size": 20
    }

    # Error response (HTTP 4xx/5xx) - Google's API error model (AIP-193)
    {
        "error": {
            "code": 404,
            "message": "API key not found",
            "status": "NOT_FOUND",
            "details": [
                {"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "NOT_FOUND", "domain": "dexter"}
            ]
        }
    }
"""

from collections.abc import Mapping
from typing import Any

from fastapi import status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from app.core.errors import ERROR_DOMAIN, ERROR_INFO_TYPE, ErrorReason, reason_for_http, status_for_http

# ============ Response helper functions ============


def ok(
    data: Any = None,
    status_code: int = status.HTTP_200_OK,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    """
    Success response - returns the data directly as the response body.

    Example:
        >>> return ok({"id": 1, "username": "admin"})
        # Response (HTTP 200):
        # {"id": 1, "username": "admin"}
    """
    # exclude_none: an optional field without a value is left out, never sent as null
    # (the shared contract, docs/api/contract.yaml).
    content = jsonable_encoder(data, exclude_none=True) if data is not None else None

    return JSONResponse(
        status_code=status_code,
        content=content,
        headers=headers,
    )


def created(
    data: Any = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    """
    Created response (HTTP 201) - returns the created resource directly.

    Example:
        >>> return created({"id": 2, "username": "newuser"})
        # Response (HTTP 201):
        # {"id": 2, "username": "newuser"}
    """
    return ok(data=data, status_code=status.HTTP_201_CREATED, headers=headers)


def no_content() -> JSONResponse:
    """
    No-content response (HTTP 204).

    For operations such as deletes that return no body.
    """
    return JSONResponse(status_code=status.HTTP_204_NO_CONTENT, content=None)


def page_response(
    items: list[Any],
    *,
    total: int,
    page: int,
    page_size: int,
    status_code: int = status.HTTP_200_OK,
) -> JSONResponse:
    """
    Paginated list response - returns {"list": [...], "total", "page", "page_size"}.

    The envelope is shared with the Go backends (PageResponse in docs/api/contract.yaml):
    `list` is always an array (never null), `total` counts every match, and `page` /
    `page_size` echo the request's pagination (see app.http.dependencies.PageParams).

    Example:
        >>> return page_response(users, total=100, page=params.page, page_size=params.page_size)
        # Response (HTTP 200):
        # {"list": [...], "total": 100, "page": 1, "page_size": 20}
    """
    return JSONResponse(
        status_code=status_code,
        content={
            "list": jsonable_encoder(items, exclude_none=True),
            "total": total,
            "page": page,
            "page_size": page_size,
        },
    )


def error(
    message: str,
    status_code: int = status.HTTP_400_BAD_REQUEST,
    *,
    reason: ErrorReason | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    """
    Error response - returns {"error": {"code", "message", "status", "details"}}.

    `code` is the HTTP status code, `status` the canonical status (google.rpc.Code
    name) and `details` carries one ErrorInfo whose `reason` is the stable name of
    the cause (see app.core.errors). `message` is for developers, in English.

    Pass `reason` for an error of the catalog: its status and HTTP status follow
    from it. Without one, the error only has an HTTP status (a framework error, a
    plain HTTPException) and its status and reason are derived from `status_code`.

    Example:
        >>> return error("API key not found", reason=ErrorReason.NOT_FOUND)
        # Response (HTTP 404):
        # {"error": {"code": 404, "message": "API key not found", "status": "NOT_FOUND",
        #            "details": [{"@type": "...ErrorInfo", "reason": "NOT_FOUND", "domain": "dexter"}]}}
    """
    if reason is not None:
        canonical, status_code, reason_name = reason.status, reason.http_status, reason.value
    else:
        canonical, reason_name = status_for_http(status_code), reason_for_http(status_code)

    body = {
        "code": status_code,
        "message": message,
        "status": canonical.value,
        "details": [{"@type": ERROR_INFO_TYPE, "reason": reason_name, "domain": ERROR_DOMAIN}],
    }
    return JSONResponse(status_code=status_code, content={"error": body}, headers=headers)
