"""
MCP server and tools

The endpoint speaks MCP's streamable HTTP transport in stateless mode: every
POST is a complete JSON-RPC exchange answered with JSON, so any worker can
serve any request and there is no session to keep.

A server is built per request and bound to the authenticated user. A tool never
trusts an argument for who the caller is: the user comes from the closure, so a
tool can only ever act for the caller.
"""

import logging
from collections.abc import MutableMapping
from dataclasses import replace
from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import Request, Response
from mcp.server._otel import OpenTelemetryMiddleware
from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field, SerializerFunctionWrapHandler, model_serializer

from app.core.logging import logger
from services.auth.models.user import User
from services.auth.services import AuthService

# Identify this server to MCP clients. Bump the version when a tool is added,
# removed or changes its shape.
SERVER_NAME = "dexter-api"
SERVER_VERSION = "1.0.0"

# Tool names. They are part of the interface agents program against: renaming
# one breaks every agent that calls it.
TOOL_GET_CURRENT_USER = "get_current_user"
TOOL_LIST_API_KEYS = "list_api_keys"

# What a tool reports when its service call fails. The cause is logged, not sent:
# an agent has no use for a database error and must not be handed one.
TOOL_FAILED = "The request could not be completed; try again later"

# The application authenticates every request and rejects cross-origin browser
# writes itself, and it is reached through a reverse proxy under its public host
# name. The SDK's Host / Origin allow-list is meant for servers on localhost.
_TRANSPORT_SECURITY = TransportSecuritySettings(enable_dns_rebinding_protection=False)


# A server lives for one request, and the SDK reports each start and stop at INFO.
logging.getLogger("mcp.server").setLevel(logging.WARNING)


class RequestTraceMiddleware(OpenTelemetryMiddleware):
    """The SDK's span for each MCP message, kept inside the trace of the HTTP request.

    The SDK parents that span on the trace context an MCP client may put into
    the message's `_meta`. Over HTTP the caller's trace arrives in the
    traceparent header, which the request's server span has already joined. A
    second trace named inside the body would split one request over two traces
    and leave its log records pointing at the wrong one, so the span is opened
    without the `_meta` and becomes a child of the request's span.
    """

    async def __call__(self, ctx: ServerRequestContext[Any, Any], call_next: CallNext) -> HandlerResult:
        async def handle(_ctx: ServerRequestContext[Any, Any]) -> HandlerResult:
            # The handlers still see the message as it was sent.
            return await call_next(ctx)

        return await super().__call__(replace(ctx, meta=None), handle)


class _ToolOutput(BaseModel):
    """Base of tool results: a field without a value is left out, never sent as null."""

    @model_serializer(mode="wrap")
    def _omit_fields_without_a_value(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        return {name: value for name, value in handler(self).items() if value is not None}


class UserOutput(_ToolOutput):
    """The user the caller is authenticated as."""

    id: UUID = Field(description="User ID (UUID)")
    username: str = Field(description="Username")
    email: str | None = Field(default=None, description="Email address; absent when the account has none")
    wallet_address: str | None = Field(
        default=None, description="The user's EVM wallet address, lower-case; absent when the account has none"
    )
    is_active: bool = Field(description="Whether the account is enabled")
    created_at: datetime | None = Field(default=None, description="When the account was created")


class ApiKeyOutput(_ToolOutput):
    """One API key, without its secret."""

    id: UUID = Field(description="API key ID (UUID)")
    name: str = Field(description="Label the user gave the key")
    key: str = Field(description="The public key identifier; the secret is never returned")
    is_active: bool = Field(description="False once the key was revoked")
    expires_at: datetime | None = Field(
        default=None, description="When the key stops working; absent when it never expires"
    )
    last_used_at: datetime | None = Field(
        default=None, description="Last time the key authenticated a request; absent when never used"
    )
    created_at: datetime | None = Field(default=None, description="When the key was created")


class ApiKeysOutput(_ToolOutput):
    """Wraps the list: a tool result is a JSON object."""

    api_keys: list[ApiKeyOutput] = Field(description="The caller's API keys, newest first")


def build_server(user: User, auth_service: AuthService) -> MCPServer:
    """Build the server one authenticated user talks to.

    Both tools are read-only examples of the pattern: take the user from the
    closure, call one service, return a typed result. To expose a new capability,
    add a tool here.
    """
    server = MCPServer(name=SERVER_NAME, version=SERVER_VERSION)
    server.middleware[:] = [
        RequestTraceMiddleware() if isinstance(middleware, OpenTelemetryMiddleware) else middleware
        for middleware in server.middleware
    ]
    read_only = ToolAnnotations(readOnlyHint=True)

    @server.tool(
        name=TOOL_GET_CURRENT_USER,
        description="Return the account the caller is authenticated as.",
        annotations=read_only,
    )
    async def get_current_user() -> UserOutput:
        return UserOutput(
            id=user.id,
            username=user.username,
            email=user.email,
            wallet_address=user.wallet_address,
            is_active=user.is_active,
            created_at=user.created_at,
        )

    @server.tool(
        name=TOOL_LIST_API_KEYS,
        description="List the caller's API keys. Secrets are never included.",
        annotations=read_only,
    )
    async def list_api_keys() -> ApiKeysOutput:
        try:
            keys = await auth_service.list_api_keys(user.id)
        except Exception as e:
            raise _tool_failed(TOOL_LIST_API_KEYS, user, e) from None
        return ApiKeysOutput(
            api_keys=[
                ApiKeyOutput(
                    id=key.id,
                    name=key.name,
                    key=key.key,
                    is_active=key.is_active,
                    expires_at=key.expires_at,
                    last_used_at=key.last_used_at,
                    created_at=key.created_at,
                )
                for key in keys
            ]
        )

    return server


def _tool_failed(tool: str, user: User, cause: Exception) -> ToolError:
    """Log why a tool call failed and return what the agent is told."""
    logger.opt(exception=cause).error(f"MCP tool failed, tool={tool}, user_id={user.id}")
    return ToolError(TOOL_FAILED)


async def serve(server: MCPServer, request: Request) -> Response:
    """Run one JSON-RPC exchange of `request` against `server` and return the answer.

    The exchange runs to completion here, inside the request, rather than while
    the response is being sent: the database session the tools use is still open.
    """
    server.streamable_http_app(json_response=True, stateless_http=True, transport_security=_TRANSPORT_SECURITY)
    manager = server.session_manager

    answer: dict[str, Any] = {"status": 500, "headers": []}
    body = bytearray()

    async def capture(message: MutableMapping[str, Any]) -> None:
        if message["type"] == "http.response.start":
            answer["status"] = message["status"]
            answer["headers"] = message.get("headers", [])
        elif message["type"] == "http.response.body":
            body.extend(message.get("body", b""))

    async with manager.run():
        await manager.handle_request(request.scope, request.receive, capture)

    headers = {
        name.decode("latin-1"): value.decode("latin-1")
        for name, value in answer["headers"]
        if name.lower() != b"content-length"
    }
    return Response(content=bytes(body), status_code=answer["status"], headers=headers)
