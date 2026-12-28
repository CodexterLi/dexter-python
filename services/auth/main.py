"""
Authentication service: the API

Accounts and every way of signing in (password, wallet, passkey, TOTP), the
login sessions, API keys, and the MCP endpoint with its OAuth authorization
server. The one issuer of the deployment's tokens.
Run with: make dev (http://localhost:8000).
"""

from app.http.factory import create_api
from services.auth.api.dependencies import get_oauth_config
from services.auth.api.mcp import add_mcp
from services.auth.api.router import build_api_router
from services.auth.config import settings
from services.auth.security.tokens import get_token_keys


def check_configuration() -> None:
    """Load what the service cannot run without: a production deployment without a
    valid signing key, or with OAuth settings the flow cannot work with, stops at startup."""
    get_token_keys()
    if settings.MCP_ENABLED and settings.MCP_OAUTH_ENABLED:
        get_oauth_config()


app = create_api(
    title="dexter-python",
    description="dexter Python backend with Web3 authentication and infrastructure services",
    routers=[build_api_router(oauth_enabled=settings.MCP_ENABLED and settings.MCP_OAUTH_ENABLED)],
    startup_checks=[check_configuration],
)

if settings.MCP_ENABLED:
    add_mcp(app, oauth_enabled=settings.MCP_OAUTH_ENABLED)
