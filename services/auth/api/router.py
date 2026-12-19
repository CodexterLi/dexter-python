"""
Every route of the authentication service, assembled in one place

Route modules only define route functions; GET /health is added by the kernel
(app.http.factory.create_api).
"""

from fastapi import APIRouter

from app.http.dependencies import API_PREFIX, API_ROUTER_OPTIONS
from app.http.routing import api_router as new_router
from services.auth.api.common import info_router, jwks_router
from services.auth.api.mcp import build_router as build_mcp_router
from services.auth.api.oauth import router as oauth_router
from services.auth.api.routes.router import router as routes_router
from services.auth.config import settings


def build_api_router(*, mcp_enabled: bool, oauth_enabled: bool = False) -> APIRouter:
    """Assemble every route of the service.

    The MCP endpoint exists only when it is switched on, and the OAuth
    authorization server only next to it: it grants access to nothing else.
    """
    router = new_router()

    router.include_router(routes_router)
    # The JWK Set sits at its well-known path so any service can find the public keys.
    router.include_router(jwks_router, tags=["Auth"])
    router.include_router(info_router, prefix=API_PREFIX, tags=["Common"], **API_ROUTER_OPTIONS)
    if mcp_enabled:
        # System paths like /health, but counted against the general rate limit.
        router.include_router(build_mcp_router(oauth_enabled=oauth_enabled), tags=["MCP"], **API_ROUTER_OPTIONS)
        if oauth_enabled:
            router.include_router(oauth_router, tags=["OAuth"], **API_ROUTER_OPTIONS)
    return router


api_router = build_api_router(mcp_enabled=settings.MCP_ENABLED, oauth_enabled=settings.MCP_OAUTH_ENABLED)
