"""
MCP endpoint route
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status

from app.http.routing import api_router
from services.auth.api.dependencies import AuthServiceDep, get_current_user_from_api_key, get_mcp_user
from services.auth.api.mcp.server import build_server, serve
from services.auth.models.user import User

# Where the MCP endpoint is served. A system path like /health: it sits outside the versioned prefix.
MCP_PATH = "/mcp"

_JSON_RPC_OBJECT = {"type": "object", "additionalProperties": True}

_DESCRIPTION = (
    "Model Context Protocol over streamable HTTP, stateless: every POST is one complete JSON-RPC exchange "
    "answered with JSON. Agents list and call the tools this service offers (tools/list, tools/call). "
    "{credentials} A tool always acts for the authenticated user. Use an MCP client library rather than "
    "writing the bodies by hand."
)
_API_KEY_ONLY = "Authenticate with an API key (X-Api-Key and X-Api-Secret)."
_API_KEY_OR_OAUTH = (
    "Authenticate with an API key (X-Api-Key and X-Api-Secret), or with an OAuth access token a user granted "
    "the client for this endpoint (Authorization: Bearer; see /.well-known/oauth-protected-resource/mcp). A "
    "browser session token is not accepted. A 401 carries a WWW-Authenticate header that names the resource "
    "metadata document."
)


def build_router(*, oauth_enabled: bool) -> APIRouter:
    """Build the router of the MCP endpoint.

    With OAuth the endpoint takes an API key or a granted access token; without
    it, API keys only. Either way the session token of a browser opens nothing here.
    """
    router = api_router()
    authenticate = get_mcp_user if oauth_enabled else get_current_user_from_api_key

    @router.post(
        MCP_PATH,
        summary="MCP endpoint for AI agents",
        description=_DESCRIPTION.format(credentials=_API_KEY_OR_OAUTH if oauth_enabled else _API_KEY_ONLY),
        response_class=Response,
        responses={
            status.HTTP_200_OK: {
                "description": "JSON-RPC 2.0 response",
                "content": {"application/json": {"schema": _JSON_RPC_OBJECT}},
            },
            status.HTTP_202_ACCEPTED: {"description": "A notification was accepted; there is no response body"},
        },
        openapi_extra={
            "requestBody": {
                "required": True,
                "description": "JSON-RPC 2.0 request, as defined by the MCP specification",
                "content": {"application/json": {"schema": _JSON_RPC_OBJECT}},
            }
        },
    )
    async def mcp_endpoint(
        request: Request,
        current_user: Annotated[User, Depends(authenticate)],
        auth_service: AuthServiceDep,
    ) -> Response:
        return await serve(build_server(current_user, auth_service), request)

    return router
