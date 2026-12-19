"""
User registration
"""

from typing import Any

from fastapi import HTTPException, status

from app.core.responses import created
from app.http.routing import api_router
from services.auth.api.dependencies import AuthServiceDep, CurrentUser
from services.auth.schemas import UserCreate, UserResponse

router = api_router()


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new user (admin required)",
)
async def register_user(
    user_in: UserCreate,
    current_user: CurrentUser,
    auth_service: AuthServiceDep,
) -> Any:
    if not current_user.is_superuser:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Permission denied",
        )

    try:
        user = await auth_service.register_user(user_in)
        return created(data=UserResponse.from_user(user))
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        ) from None
