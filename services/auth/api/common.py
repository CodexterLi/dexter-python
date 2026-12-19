"""
The key set tokens are verified with, and the API info
"""

from fastapi import Response

from app.core.security.jwt import JWKS_PATH
from app.http.routing import api_router
from services.auth.schemas.common import ApiInfoResponse, JWKSResponse
from services.auth.security.tokens import get_token_keys

# How long a verifier may cache the key set; bounds how quickly a rotated key is picked up.
JWKS_CACHE_SECONDS = 300

info_router = api_router()
jwks_router = api_router()


@jwks_router.get(
    JWKS_PATH,
    summary="Token verification keys (JWK Set)",
    description=(
        "Public keys for verifying the tokens this service issues.\n\n"
        "Other services verify tokens locally with these keys: no shared secret, and\n"
        "no call back to this service on every request. Public keys only."
    ),
)
async def jwks(response: Response) -> JWKSResponse:
    response.headers["Cache-Control"] = f"public, max-age={JWKS_CACHE_SECONDS}"
    return JWKSResponse.model_validate(get_token_keys().verifier.jwks())


@info_router.get("/info", summary="Get API info")
async def api_info() -> ApiInfoResponse:
    return ApiInfoResponse(
        name="dexter-python",
        version="0.1.0",
        description="dexter Python backend with authentication, database, Redis and WebSocket",
    )
