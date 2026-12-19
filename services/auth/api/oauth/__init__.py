"""
OAuth 2.1 authorization server of the MCP endpoint

The endpoints MCP clients discover and use to get a token: the two metadata
documents, the authorization endpoint with its consent page, and the token
endpoint. An inbound adapter like the other routes: the rules are in
services.auth.services.oauth.
"""

from services.auth.api.oauth.routes import router

__all__ = ["router"]
