"""
The cookies a browser session keeps its tokens in

Every service reads the access token from its cookie (app.http.auth); only this
service sets and clears them.
"""

from datetime import UTC, datetime, timedelta

from fastapi import Response

from app.core.logging import logger
from app.core.time import utc_now
from app.http.auth import ACCESS_TOKEN_COOKIE_NAME, REFRESH_TOKEN_COOKIE_NAME
from services.auth.config import settings


def _set_cookie(response: Response, key: str, value: str, expires: datetime, debug_name: str) -> None:
    """Set an HTTP-only cookie"""
    expires_utc = expires.astimezone(UTC)
    logger.debug(f"Set {debug_name} cookie, expires (UTC): {expires_utc}")

    response.set_cookie(
        key=key,
        value=value,
        httponly=True,
        secure=settings.COOKIE_SECURE,
        domain=settings.COOKIE_DOMAIN,
        samesite="lax",
        expires=expires_utc,
        path="/",
    )


def set_access_token_cookie(response: Response, access_token: str) -> None:
    """Set the access token cookie"""
    expires = utc_now() + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    _set_cookie(response, ACCESS_TOKEN_COOKIE_NAME, access_token, expires, "access token")


def set_refresh_token_cookie(response: Response, refresh_token: str) -> None:
    """Set the refresh token cookie"""
    expires = utc_now() + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)
    _set_cookie(response, REFRESH_TOKEN_COOKIE_NAME, refresh_token, expires, "refresh token")


def clear_auth_cookies(response: Response) -> None:
    """Clear authentication cookies"""
    # A browser only drops a cookie when the deletion names the domain and path it was set with.
    for key in (ACCESS_TOKEN_COOKIE_NAME, REFRESH_TOKEN_COOKIE_NAME):
        response.delete_cookie(
            key=key,
            path="/",
            domain=settings.COOKIE_DOMAIN,
            secure=settings.COOKIE_SECURE,
            httponly=True,
            samesite="lax",
        )
