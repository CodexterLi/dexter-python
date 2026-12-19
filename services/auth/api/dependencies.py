"""
Dependencies of the authentication service's routes

Who the caller is, as a full user record (the kernel's app.http.auth gives other
services the user ID only), the services behind the routes, and the stricter
rate limit of the endpoints that hand out tokens.
"""

from functools import cache
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status

from app.config.settings import settings as kernel_settings
from app.db.redis import get_redis
from app.http.auth import credentials_exception, get_token
from app.http.dependencies import DBSessionDep, rate_limit
from services.auth.config import settings
from services.auth.models.user import User
from services.auth.services import AuthService, InvalidTokenException
from services.auth.services.exceptions import UserInactiveException
from services.auth.services.oauth import SCOPE_MCP, OAuthConfig, OAuthService, load_oauth_config
from services.auth.services.oauth_clients import ClientResolver, fetch_client_document
from services.auth.services.passkeys import PasskeyService


def get_auth_service(db: DBSessionDep) -> AuthService:
    """Return an AuthService instance."""
    return AuthService(db, get_redis())


AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]


# ============ User Authentication Dependencies ============


async def get_current_user(
    request: Request,
    auth_service: AuthServiceDep,
    token: Annotated[str | None, Depends(get_token)],
) -> User:
    """Get the current user."""
    if not token:
        raise credentials_exception()

    # Only a rejected token is a 401. A failure to reach the session store propagates
    # as a server error: a 401 would make clients drop a session that is in fact valid.
    try:
        return await auth_service.authenticate(token)
    except InvalidTokenException:
        raise credentials_exception() from None


async def get_current_active_user(
    current_user: Annotated[User, Depends(get_current_user)],
) -> User:
    """Get the current active user; a disabled account is refused as USER_INACTIVE (403)."""
    if not current_user.is_active:
        raise UserInactiveException()
    return current_user


async def get_current_superuser(
    current_user: Annotated[User, Depends(get_current_user)],
) -> User:
    """Get the current superuser."""
    if not current_user.is_superuser:
        raise HTTPException(status_code=403, detail="Permission denied")
    return current_user


# ============ API Key Authentication ============


async def get_current_user_from_api_key(
    request: Request,
    auth_service: AuthServiceDep,
) -> User:
    """
    Authenticate via X-Api-Key + X-Api-Secret.

    Used for programmatic API access (SDKs, scripts, etc.).
    """
    api_key = request.headers.get("X-Api-Key")
    api_secret = request.headers.get("X-Api-Secret")

    if not api_key or not api_secret:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="missing X-Api-Key or X-Api-Secret",
        )

    try:
        return await auth_service.authenticate_api_key(api_key, api_secret)
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(e),
        ) from None


# ============ Flexible Authentication (API Key or JWT) ============


async def get_current_user_flexible(
    request: Request,
    auth_service: AuthServiceDep,
) -> User:
    """
    Authenticate with an API key or with a signed-in user's access token (cookie/header).

    For endpoints that serve both programs and browsers. A request that names an
    API key (X-Api-Key) is judged on that key alone: a wrong secret is a 401 even
    when a valid token comes with it, so a caller can never be mistaken about
    which credential let it in. Only credential problems are 401; a failure to
    reach the database or the session store propagates as a server error.
    """
    if request.headers.get("X-Api-Key"):
        return await get_current_user_from_api_key(request, auth_service)

    user = await get_current_user(request, auth_service, await get_token(request))
    if not user.is_active:
        raise UserInactiveException()
    return user


# ============ Rate Limiting ============

RATE_LIMIT_AUTH = "auth"  # the endpoints that hand out tokens, on top of the general rule

limit_auth_requests = rate_limit(
    RATE_LIMIT_AUTH, lambda: (settings.RATE_LIMIT_AUTH_REQUESTS, settings.RATE_LIMIT_AUTH_WINDOW_SECONDS)
)


def get_passkey_service(db: DBSessionDep, auth_service: AuthServiceDep) -> PasskeyService:
    """Return a PasskeyService instance."""
    return PasskeyService(db, get_redis(), auth_service)


PasskeyServiceDep = Annotated[PasskeyService, Depends(get_passkey_service)]


# ============ OAuth authorization of the MCP endpoint ============


@cache
def get_oauth_config() -> OAuthConfig:
    """Return the OAuth configuration, loading it on first use.

    The lifespan loads it at startup, so a setting the flow cannot work with
    stops the process instead of failing the first authorization.
    """
    return load_oauth_config(settings, environment=kernel_settings.ENVIRONMENT)


OAuthConfigDep = Annotated[OAuthConfig, Depends(get_oauth_config)]


def get_oauth_service(auth_service: AuthServiceDep, config: OAuthConfigDep) -> OAuthService:
    """Return an OAuthService instance."""
    fetch = fetch_client_document if config.client_metadata_documents else None
    return OAuthService(auth_service, config, ClientResolver(config.clients, get_redis(), config.issuer, fetch))


OAuthServiceDep = Annotated[OAuthService, Depends(get_oauth_service)]


async def get_mcp_user(request: Request, auth_service: AuthServiceDep, oauth_service: OAuthServiceDep) -> User:
    """
    Authenticate a request to the MCP endpoint.

    An agent brings one of two credentials: an API key (X-Api-Key / X-Api-Secret),
    or an OAuth access token a user granted it for this endpoint. The session
    token of a browser, cookie or bearer, is deliberately not one of them:
    nobody granted it to an agent, and no cookie is read here.

    A request that names an API key is judged on that key alone. Only credential
    problems are 401, with a challenge that tells a client where to get a token
    (RFC 9728); a failure to reach the database or the session store propagates
    as a server error.
    """
    if request.headers.get("X-Api-Key"):
        return await get_current_user_from_api_key(request, auth_service)

    challenge = f'resource_metadata="{oauth_service.config.resource_metadata_url}", scope="{SCOPE_MCP}"'
    authorization = request.headers.get("Authorization") or ""
    token = authorization.removeprefix("Bearer ") if authorization.startswith("Bearer ") else ""
    if not token:
        # No credentials at all: say where to get some, and nothing else.
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="missing access token",
            headers={"WWW-Authenticate": f"Bearer {challenge}"},
        )

    try:
        return await oauth_service.authenticate(token)
    except InvalidTokenException:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid or expired access token",
            headers={"WWW-Authenticate": f'Bearer error="invalid_token", {challenge}'},
        ) from None


CurrentUser = Annotated[User, Depends(get_current_active_user)]
SuperUser = Annotated[User, Depends(get_current_superuser)]
FlexibleCurrentUser = Annotated[User, Depends(get_current_user_flexible)]
