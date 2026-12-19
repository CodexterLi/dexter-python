"""
Business route aggregation of the authentication service.

Mounts its domain routers under the /api/v1 prefix (the contract shared with
the Go backends and the frontends); domain packages only define route functions.
"""

from app.http.dependencies import API_PREFIX, API_ROUTER_OPTIONS
from app.http.routing import api_router
from services.auth.api.routes.api_keys import router as api_keys_router
from services.auth.api.routes.auth import router as auth_router
from services.auth.api.routes.passkeys import router as passkeys_router

router = api_router(prefix=API_PREFIX, **API_ROUTER_OPTIONS)
router.include_router(auth_router, prefix="/auth", tags=["Auth"])
router.include_router(api_keys_router, prefix="/api-keys", tags=["API Keys"])
router.include_router(passkeys_router, prefix="/passkeys", tags=["Passkeys"])
