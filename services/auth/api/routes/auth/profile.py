"""
User profile
"""

from typing import Any

from app.api.routing import api_router
from app.core.responses import ok
from services.auth.api.dependencies import CurrentUser
from services.auth.schemas import UserResponse

router = api_router()


@router.get("/me", response_model=UserResponse, summary="Get current user profile")
async def get_current_user_info(
    current_user: CurrentUser,
) -> Any:
    return ok(data=UserResponse.from_user(current_user))
