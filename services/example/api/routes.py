"""
The example service's HTTP routes: one that needs a signed-in user.
"""

from uuid import UUID

from pydantic import BaseModel, Field

from app.http.auth import CurrentUserId
from app.http.dependencies import API_PREFIX, API_ROUTER_OPTIONS
from app.http.routing import api_router
from services.example.config import settings

# Every route of the service sits under a prefix of its own, which is how the
# reverse proxy tells its requests from those of the other services.
router = api_router(prefix=f"{API_PREFIX}/example", tags=["Example"], **API_ROUTER_OPTIONS)


class GreetingResponse(BaseModel):
    """Who the caller is, as this service knows it."""

    user_id: UUID = Field(description="ID of the signed-in user")
    message: str = Field(description="A greeting")


@router.get("/me", summary="Greet the signed-in user")
async def me(user_id: CurrentUserId) -> GreetingResponse:
    return GreetingResponse(user_id=user_id, message=f"{settings.GREETING}, {user_id}")
