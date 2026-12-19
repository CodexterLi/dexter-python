"""
Request ID

Every HTTP request gets an ID: a well-formed X-Request-ID sent by the gateway or
client is adopted, anything else is replaced by a generated UUIDv7. The ID is
exposed three ways:

- the X-Request-ID response header, so a client report can be matched to the logs;
- `get_request_id()` (and `request.state.request_id`) for application code;
- the `request_id` field of every log record written while the request is handled.

The header name and the validation rule are shared with the Go backends
(docs/api/contract.yaml), so a gateway can pass one ID through any of them.
"""

import re
import uuid
from contextvars import ContextVar
from typing import TypeGuard

from loguru import logger
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

REQUEST_ID_HEADER = "X-Request-ID"

# 1 to 64 letters, digits, '-', '_' or '.'. Anything else is replaced, so untrusted
# input (newlines, quotes, oversized values) never reaches the logs.
_VALID_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")

_request_id: ContextVar[str] = ContextVar("request_id", default="")


def new_request_id() -> str:
    """Return a new request ID: a UUIDv7, so IDs sort by the time the request arrived."""
    return str(uuid.uuid7())


def is_valid_request_id(value: str | None) -> TypeGuard[str]:
    """Report whether an incoming header value is safe to adopt as the request ID."""
    return value is not None and _VALID_REQUEST_ID.fullmatch(value) is not None


def get_request_id() -> str:
    """Return the ID of the request being handled, or "" outside a request."""
    return _request_id.get()


class RequestIDMiddleware:
    """ASGI middleware that assigns the request ID and echoes it on the response.

    Register it last (outermost) so responses produced by other middleware, such as
    CORS preflights and CSRF rejections, carry the header too. The handler for
    unexpected errors runs outside every middleware and adds the header itself
    (see app.core.exceptions.internal_exception_handler).
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = Headers(scope=scope).get(REQUEST_ID_HEADER)
        request_id = incoming if is_valid_request_id(incoming) else new_request_id()
        # The scope outlives this middleware, so the 500 handler can still read the ID.
        scope.setdefault("state", {})["request_id"] = request_id

        async def send_with_request_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
            await send(message)

        token = _request_id.set(request_id)
        try:
            with logger.contextualize(request_id=request_id):
                await self.app(scope, receive, send_with_request_id)
        finally:
            _request_id.reset(token)
