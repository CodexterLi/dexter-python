"""
The MCP endpoint in the OpenAPI definition

FastAPI leaves the route of app.mcp() out of the schema. The endpoint is part of
the API contract (docs/api/contract.yaml), so its operation is described here.
"""

from typing import Any

from fastapi import FastAPI, status

from app.http.dependencies import API_ROUTER_OPTIONS

# Where the MCP endpoint is served. A system path like /health: it sits outside the versioned prefix.
MCP_PATH = "/mcp"

_JSON_RPC = {"application/json": {"schema": {"type": "object", "additionalProperties": True}}}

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


def document_endpoint(app: FastAPI, *, oauth_enabled: bool) -> None:
    """Add the endpoint's operation to the schema the application generates."""
    too_many_requests = status.HTTP_429_TOO_MANY_REQUESTS
    operation = {
        "tags": ["MCP"],
        "summary": "MCP endpoint for AI agents",
        "description": _DESCRIPTION.format(credentials=_API_KEY_OR_OAUTH if oauth_enabled else _API_KEY_ONLY),
        "operationId": "mcp_endpoint_mcp_post",
        "requestBody": {
            "required": True,
            "description": "JSON-RPC 2.0 request, as defined by the MCP specification",
            "content": _JSON_RPC,
        },
        "responses": {
            "200": {"description": "JSON-RPC 2.0 response", "content": _JSON_RPC},
            "202": {"description": "A notification was accepted; there is no response body"},
            str(too_many_requests): API_ROUTER_OPTIONS["responses"][too_many_requests],
        },
    }
    generate_openapi = app.openapi

    def openapi_with_mcp() -> dict[str, Any]:
        schema = generate_openapi()
        schema["paths"][MCP_PATH] = {"post": operation}
        return schema

    # Set on the instance, as app.http.docs does: mypy refuses an assignment to a method.
    vars(app)["openapi"] = openapi_with_mcp
