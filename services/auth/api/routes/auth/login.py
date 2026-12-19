"""
Login, logout, and token refresh
"""

from fastapi import Depends, HTTPException, Request, Response, status

from app.core.exceptions import internal_exception_handler
from app.http.auth import get_token_from_header
from app.http.routing import api_router
from services.auth.api.dependencies import AuthServiceDep, CurrentUser, limit_auth_requests
from services.auth.schemas import LoginRequest, TokenResponse
from services.auth.security import (
    ACCESS_TOKEN_COOKIE_NAME,
    REFRESH_TOKEN_COOKIE_NAME,
    clear_auth_cookies,
    set_access_token_cookie,
    set_refresh_token_cookie,
)

router = api_router()


@router.post(
    "/login",
    summary="User login",
    dependencies=[Depends(limit_auth_requests)],
)
async def login(
    response: Response,
    login_data: LoginRequest,
    auth_service: AuthServiceDep,
) -> TokenResponse:
    try:
        _user, tokens = await auth_service.login(
            username=login_data.username,
            password=login_data.password,
            totp_code=login_data.totp_code,
        )

        set_access_token_cookie(response, tokens["access_token"])
        set_refresh_token_cookie(response, tokens["refresh_token"])

        return TokenResponse(expires_in=tokens["expires_in"])

    except ValueError as e:
        error_msg = str(e)
        if "TOTP code required" in error_msg:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=error_msg,
            ) from None
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=error_msg,
        ) from None


@router.post(
    "/refresh",
    summary="Refresh access token",
    description=(
        "Exchanges the refresh token cookie for new tokens of the same session. A refresh token works once: "
        "presenting one that was already exchanged ends the session."
    ),
    dependencies=[Depends(limit_auth_requests)],
)
async def refresh_token(
    request: Request,
    response: Response,
    auth_service: AuthServiceDep,
) -> TokenResponse:
    refresh_token_cookie = request.cookies.get(REFRESH_TOKEN_COOKIE_NAME)
    if not refresh_token_cookie:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid refresh token",
        )

    _user, tokens = await auth_service.refresh_tokens(refresh_token_cookie)

    set_access_token_cookie(response, tokens["access_token"])
    set_refresh_token_cookie(response, tokens["refresh_token"])

    return TokenResponse(expires_in=tokens["expires_in"])


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    response_model=None,
    summary="User logout",
    description=(
        "Ends the session of the presented tokens and clears the auth cookies. "
        "No valid token is required: a client whose tokens expired can still log out."
    ),
)
async def logout(
    request: Request,
    response: Response,
    auth_service: AuthServiceDep,
) -> Response | None:
    access_token = request.cookies.get(ACCESS_TOKEN_COOKIE_NAME) or await get_token_from_header(request)
    refresh_token_cookie = request.cookies.get(REFRESH_TOKEN_COOKIE_NAME)

    try:
        await auth_service.logout(access_token, refresh_token_cookie)
    except Exception as e:
        # The session could not be ended, so this is not a successful logout. The
        # cookies go all the same: the browser must stop presenting them.
        failure = await internal_exception_handler(request, e)
        clear_auth_cookies(failure)
        return failure

    clear_auth_cookies(response)
    return None


@router.post(
    "/logout-all",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Log out of all sessions",
    description="Ends every session of the current user, on every device, and clears the auth cookies.",
)
async def logout_all(
    response: Response,
    current_user: CurrentUser,
    auth_service: AuthServiceDep,
) -> None:
    # Cookies are cleared only once the sessions are gone: if revoking fails,
    # this session is still the user's way back in.
    await auth_service.revoke_sessions(current_user.id)
    clear_auth_cookies(response)
