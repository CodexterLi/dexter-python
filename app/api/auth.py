"""
Who the caller is, for every service

The access token of a signed-in user comes in the Authorization header (Bearer)
or in the cookie services/auth sets. A service verifies it with the public keys
of services/auth (app.core.security.jwt) and, for a token of this deployment,
checks in Redis that its login session is still alive: logout and revocation
take effect at once in every service. It learns the user ID and nothing more;
the account itself is services/auth's.
"""

from typing import Annotated
from uuid import UUID

import jwt
from fastapi import Depends, HTTPException, Request, status

from app.core.security.jwt import TOKEN_TYPE_ACCESS, verify_token
from app.db.redis import get_redis
from app.db.redis_keys import SESSION_FIELD_USER_ID, SessionKeys

# Where services/auth puts the tokens of a browser session.
ACCESS_TOKEN_COOKIE_NAME = "access_token"
REFRESH_TOKEN_COOKIE_NAME = "refresh_token"


async def get_token_from_cookie(request: Request) -> str | None:
    """Get the token from the cookie."""
    return request.cookies.get(ACCESS_TOKEN_COOKIE_NAME)


async def get_token_from_header(request: Request) -> str | None:
    """Get the token from the Authorization header (supports Bearer/MCP)."""
    auth = request.headers.get("Authorization")
    if not auth:
        return None

    for prefix in ("Bearer ", "MCP "):
        if auth.startswith(prefix):
            return auth[len(prefix) :]
    return None


async def get_token(request: Request) -> str | None:
    """Get the token (header first, then cookie)."""
    return await get_token_from_header(request) or await get_token_from_cookie(request)


def credentials_exception() -> HTTPException:
    """The 401 every rejected credential is answered with."""
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid authentication credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_current_user_id(token: Annotated[str | None, Depends(get_token)]) -> UUID:
    """Return the ID of the user a valid access token belongs to.

    Only a rejected token is a 401. A failure to reach the session store propagates
    as a server error: a 401 would make clients drop a session that is in fact valid.
    """
    if not token:
        raise credentials_exception()
    try:
        claims = verify_token(token, expected_type=TOKEN_TYPE_ACCESS)
    except jwt.InvalidTokenError:
        raise credentials_exception() from None

    if claims.local:
        if claims.session_id is None:
            raise credentials_exception()
        # A session only vouches for its own user.
        session_user = await get_redis().hget(SessionKeys.session(claims.session_id), SESSION_FIELD_USER_ID)
        if session_user is None or _text(session_user) != str(claims.user_id):
            raise credentials_exception()
    return claims.user_id


def _text(value: bytes | str) -> str:
    """Decode a Redis reply; the shared client returns bytes."""
    return value.decode() if isinstance(value, bytes) else value


CurrentUserId = Annotated[UUID, Depends(get_current_user_id)]
