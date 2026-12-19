"""
TOTP two-factor authentication
"""

from typing import Any

from fastapi import HTTPException, status

from app.core.responses import ok
from app.http.routing import api_router
from services.auth.api.dependencies import AuthServiceDep, CurrentUser
from services.auth.schemas import TOTPSetupResponse, TOTPVerifyRequest, UserResponse

router = api_router()


@router.post("/totp/setup", summary="Set up TOTP two-factor authentication")
async def setup_totp(
    current_user: CurrentUser,
    auth_service: AuthServiceDep,
) -> TOTPSetupResponse:
    result = await auth_service.setup_totp(current_user.id, current_user.username)
    return TOTPSetupResponse(**result)


@router.post("/totp/verify", response_model=UserResponse, summary="Verify and enable TOTP two-factor authentication")
async def verify_totp(
    totp_data: TOTPVerifyRequest,
    current_user: CurrentUser,
    auth_service: AuthServiceDep,
) -> Any:
    try:
        updated_user = await auth_service.verify_and_enable_totp(
            user_id=current_user.id,
            totp_secret=current_user.totp_secret,
            totp_code=totp_data.totp_code,
        )
        return ok(data=UserResponse.from_user(updated_user))
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        ) from None


@router.post("/totp/disable", response_model=UserResponse, summary="Disable TOTP two-factor authentication")
async def disable_totp(
    current_user: CurrentUser,
    auth_service: AuthServiceDep,
) -> Any:
    try:
        updated_user = await auth_service.disable_totp(
            user_id=current_user.id,
            totp_enabled=current_user.totp_enabled,
        )
        return ok(data=UserResponse.from_user(updated_user))
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        ) from None
