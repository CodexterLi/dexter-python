"""
MCP server and tools

app.mcp() serves MCP's streamable HTTP transport in stateless mode: every POST
is a complete JSON-RPC exchange, so any worker can serve any request and there
is no session to keep.

A tool never trusts an argument for who the caller is: it takes a CallerDep,
which is the user the request was authenticated as and is not offered to the
agent as an argument, so a tool can only ever act for the caller.
"""

import asyncio
import logging
from datetime import datetime
from functools import partial
from uuid import UUID

import fastmcp
from fastapi import FastAPI
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.tools import ToolResult
from mcp.types import CallToolRequestParams, ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field
from starlette.routing import Route

from app.core.logging import logger
from app.core.tracing import record_exception, start_span
from services.auth.api.mcp.auth import AgentAuth, CallerDep, OpenServices, open_services
from services.auth.api.mcp.openapi import MCP_PATH, document_endpoint

# Identify this server to MCP clients. Bump the version when a tool is added,
# removed or changes its shape.
SERVER_NAME = "dexter-api"
SERVER_VERSION = "1.1.0"

# Tool names. They are part of the interface agents program against: renaming
# one breaks every agent that calls it.
TOOL_GET_CURRENT_USER = "get_current_user"
TOOL_LIST_API_KEYS = "list_api_keys"

# What a tool reports when it fails. The cause is logged, not sent: an agent has
# no use for a database error and must not be handed one.
TOOL_FAILED = "The request could not be completed; try again later"

READ_ONLY = ToolAnnotations(readOnlyHint=True)


def _has_no_value(value: object) -> bool:
    return value is None


class _ToolOutput(BaseModel):
    """Base of tool results, read from the model of the same fields.

    A field without a value is left out, never sent as null: declare an optional field
    with `exclude_if=_has_no_value`. A serializer that drops them would do the same to
    the result, but it hides the fields from the output schema agents are given.
    """

    model_config = ConfigDict(from_attributes=True)


class UserOutput(_ToolOutput):
    """The user the caller is authenticated as."""

    id: UUID = Field(description="User ID (UUID)")
    username: str = Field(description="Username")
    email: str | None = Field(
        default=None, exclude_if=_has_no_value, description="Email address; absent when the account has none"
    )
    wallet_address: str | None = Field(
        default=None,
        exclude_if=_has_no_value,
        description="The user's EVM wallet address, lower-case; absent when the account has none",
    )
    is_active: bool = Field(description="Whether the account is enabled")
    created_at: datetime | None = Field(
        default=None, exclude_if=_has_no_value, description="When the account was created"
    )


class ApiKeyOutput(_ToolOutput):
    """One API key, without its secret."""

    id: UUID = Field(description="API key ID (UUID)")
    name: str = Field(description="Label the user gave the key")
    key: str = Field(description="The public key identifier; the secret is never returned")
    is_active: bool = Field(description="False once the key was revoked")
    expires_at: datetime | None = Field(
        default=None, exclude_if=_has_no_value, description="When the key stops working; absent when it never expires"
    )
    last_used_at: datetime | None = Field(
        default=None,
        exclude_if=_has_no_value,
        description="Last time the key authenticated a request; absent when never used",
    )
    created_at: datetime | None = Field(default=None, exclude_if=_has_no_value, description="When the key was created")


class ApiKeysOutput(_ToolOutput):
    """Wraps the list: a tool result is a JSON object."""

    api_keys: list[ApiKeyOutput] = Field(description="The caller's API keys, newest first")


def _add_tools(server: FastMCP) -> None:
    """Register the tools.

    Both are read-only examples of the pattern: take the caller, call one service,
    return a typed result. The docstring is what agents read. To expose a new
    capability, add a tool here.
    """

    @server.tool(name=TOOL_GET_CURRENT_USER, annotations=READ_ONLY)
    async def get_current_user(caller: CallerDep) -> UserOutput:
        """Return the account the caller is authenticated as."""
        return UserOutput.model_validate(caller.user)

    @server.tool(name=TOOL_LIST_API_KEYS, annotations=READ_ONLY)
    async def list_api_keys(caller: CallerDep) -> ApiKeysOutput:
        """List the caller's API keys. Secrets are never included."""
        keys = await caller.auth_service.list_api_keys(caller.user.id)
        return ApiKeysOutput(api_keys=[ApiKeyOutput.model_validate(key) for key in keys])


class ToolCallMiddleware(Middleware):
    """One span per tool call, and one answer for every tool that fails unexpectedly."""

    async def on_call_tool(
        self,
        context: MiddlewareContext[CallToolRequestParams],
        call_next: CallNext[CallToolRequestParams, ToolResult],
    ) -> ToolResult:
        name = context.message.name
        with start_span(f"tools/call {name}", attributes={"gen_ai.tool.name": name}) as span:
            try:
                return await call_next(context)
            except Exception as exc:
                record_exception(span, exc.__cause__ or exc)
                if isinstance(exc, ToolError) and exc.__cause__ is not None:
                    # FastMCP has logged the cause and hidden it behind an error of its own.
                    raise ToolError(TOOL_FAILED) from None
                raise
            except (asyncio.CancelledError, KeyboardInterrupt, SystemExit):
                raise
            except BaseException as exc:
                # FastMCP lets these through (a panic in a Rust extension is one). The requests of
                # the whole process run in one task group, which such an exception would end: the
                # endpoint would answer 500 from then on, until a restart.
                record_exception(span, exc)
                logger.opt(exception=exc).error(f"MCP tool failed, tool={name}")
                raise ToolError(TOOL_FAILED) from None


def _configure_fastmcp() -> None:
    """Set what app.mcp() takes from FastMCP's global settings rather than as arguments."""
    # Every answer is one JSON document; there is nothing to stream.
    fastmcp.settings.json_response = True
    # Except subscriptions/listen, which streams whatever the setting above says and would hold
    # its database session for as long as a client stays. The tools never change while the
    # process runs, so there is nothing to subscribe to.
    fastmcp.settings.enable_subscriptions_listen = False
    # FastMCP would parent its spans on the trace context an MCP client may put into the
    # message's `_meta`. Over HTTP the caller's trace arrives in the traceparent header, which
    # the request's server span has already joined; a second trace named inside the body would
    # split one request over two. ToolCallMiddleware opens the span of a tool call instead.
    fastmcp.settings.telemetry_mode = "off"
    # The Host / Origin allow-list is meant for servers on localhost. The application is reached
    # through a reverse proxy under its public host name, authenticates every request and
    # rejects cross-origin browser writes itself (app.core.security.csrf).
    fastmcp.settings.http_allowed_hosts = ["*"]
    fastmcp.settings.http_allowed_origins = ["*"]


def add_mcp(app: FastAPI, *, oauth_enabled: bool, services: OpenServices | None = None) -> None:
    """Serve the MCP endpoint on `app`, which must run its lifespan for it to answer.

    With OAuth the endpoint takes an API key or a granted access token; without
    it, API keys only. Either way the session token of a browser opens nothing here.
    Tests pass `services` to put their own behind the endpoint.
    """
    _configure_fastmcp()
    server = app.mcp(
        MCP_PATH,
        name=SERVER_NAME,
        version=SERVER_VERSION,
        auth=AgentAuth(services or partial(open_services, oauth_enabled=oauth_enabled)),
        middleware=[ToolCallMiddleware()],
    )
    _add_tools(server)
    # FastMCP takes DELETE as well, for a client to end its session: a stateless server has none.
    (route,) = (route for route in app.routes if isinstance(route, Route) and route.path == MCP_PATH)
    route.methods = {"POST"}
    document_endpoint(app, oauth_enabled=oauth_enabled)
    # The SDK reports the end of every request's transport at INFO. Set on the logger itself:
    # app.core.logging gives each logger a level of its own, so none is inherited.
    logging.getLogger("mcp.server.streamable_http").setLevel(logging.WARNING)
