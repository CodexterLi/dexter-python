"""
Who may call the MCP endpoint

FastAPI's dependencies do not apply to app.mcp(), so what a route would declare
(the rate limit, the authenticated user, a database session) is done here, in
the middleware of FastMCP's authentication provider. The rules themselves are
the ones the HTTP routes use: limit_api_requests and get_mcp_user.
"""

from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from typing import Annotated

from fastapi import HTTPException, Request, Response
from fastmcp.dependencies import Depends
from fastmcp.server.auth import AccessToken, AuthProvider
from fastmcp.server.dependencies import get_http_request
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from opentelemetry import trace
from starlette.middleware import Middleware
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.exceptions import (
    APIException,
    api_exception_handler,
    http_exception_handler,
    internal_exception_handler,
)
from app.core.tracing import record_exception
from app.db.postgres import get_db
from app.http.dependencies import limit_api_requests
from services.auth.api.dependencies import (
    get_auth_service,
    get_current_user_from_api_key,
    get_mcp_user,
    get_oauth_config,
    get_oauth_service,
)
from services.auth.models.user import User
from services.auth.services import AuthService
from services.auth.services.oauth import OAuthService


@dataclass(frozen=True)
class Services:
    """The services one request to the endpoint uses. Without `oauth`, only API keys are accepted."""

    auth: AuthService
    oauth: OAuthService | None


type OpenServices = Callable[[], AbstractAsyncContextManager[Services]]


@asynccontextmanager
async def open_services(*, oauth_enabled: bool) -> AsyncIterator[Services]:
    """Build the services on a database session that stays open until the request is answered."""
    async with asynccontextmanager(get_db)() as db:
        auth_service = get_auth_service(db)
        oauth_service = get_oauth_service(auth_service, get_oauth_config()) if oauth_enabled else None
        yield Services(auth=auth_service, oauth=oauth_service)


@dataclass(frozen=True)
class Caller:
    """The authenticated user a tool acts for, and the service it calls."""

    user: User
    auth_service: AuthService


def _get_caller() -> Caller:
    caller: Caller = get_http_request().state.mcp_caller
    return caller


# How a tool learns whom it acts for. FastMCP's Depends, not FastAPI's: FastMCP would
# offer a parameter declared with FastAPI's to the agent as an argument to fill in.
CallerDep = Annotated[Caller, Depends(_get_caller)]


class AgentAuth(AuthProvider):
    """Authenticates agents by API key or granted OAuth token.

    It serves no routes: the authorization server and its metadata are the
    service's own (services/auth/api/oauth).
    """

    def __init__(self, open_services: OpenServices) -> None:
        super().__init__()
        self._open_services = open_services

    def get_middleware(self) -> list[Middleware]:
        return [Middleware(AgentAuthMiddleware, open_services=self._open_services)]


class AgentAuthMiddleware:
    """Limits, authenticates and runs one request; a refusal leaves in the shared error body."""

    def __init__(self, app: ASGIApp, open_services: OpenServices) -> None:
        self.app = app
        self.open_services = open_services

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive)
        started = False

        async def track_start(message: Message) -> None:
            nonlocal started
            started = True
            await send(message)

        try:
            # Counted before authentication: a flood of bad credentials is limited too.
            await limit_api_requests(request)
            async with self.open_services() as services:
                user = await _authenticate(request, services)
                request.state.mcp_caller = Caller(user=user, auth_service=services.auth)
                await self.app(_authenticated_scope(scope, user), receive, track_start)
        except Exception as exc:
            if started:
                raise
            await (await _error_response(request, exc))(scope, receive, send)


async def _authenticate(request: Request, services: Services) -> User:
    if services.oauth is None:
        return await get_current_user_from_api_key(request, services.auth)
    return await get_mcp_user(request, services.auth, services.oauth)


async def _error_response(request: Request, exc: Exception) -> Response:
    """Answer a failure the way the application answers it on a route of its own.

    Its handlers never see one from here: FastMCP's app is an application in itself
    and would turn it into a plain text 500 first.
    """
    if isinstance(exc, APIException):
        return await api_exception_handler(request, exc)
    if isinstance(exc, HTTPException):
        return await http_exception_handler(request, exc)
    record_exception(trace.get_current_span(), exc)
    return await internal_exception_handler(request, exc)


def _authenticated_scope(scope: Scope, user: User) -> Scope:
    """Return the scope as FastMCP's own guard, which runs next, wants to see it.

    That guard knows bearer tokens only: it looks for an Authorization header and an
    authenticated user, and refuses a request without them. An API key has no such
    header, so a placeholder stands in for whichever credential was checked.
    """
    headers = [(name, value) for name, value in scope["headers"] if name != b"authorization"]
    token = AccessToken(token="", client_id="agent", scopes=[], subject=str(user.id))
    return {
        **scope,
        "headers": [*headers, (b"authorization", b"Bearer checked")],
        "user": AuthenticatedUser(token),
    }
