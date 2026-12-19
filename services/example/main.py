"""
Example service: the API

The template a business service starts from: copy the directory, rename it,
keep what it needs. The kernel builds the application (app.http.factory.create_api);
the service brings its routes. It verifies the callers' tokens with the public
keys of services/auth and never signs one.
Run with: make dev SERVICE=example PORT=8100 (http://localhost:8100).
"""

from app.core.security.jwt import get_verification_keys
from app.http.factory import create_api
from services.example.api.routes import router
from services.example.api.websocket import router as websocket_router


def check_configuration() -> None:
    """Refuse to start without the keys that verify the callers' tokens (JWT_PUBLIC_KEYS in production)."""
    get_verification_keys()


app = create_api(
    title="Example Service",
    description="Business service template",
    routers=[router, websocket_router],
    startup_checks=[check_configuration],
)
