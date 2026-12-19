"""
User schemas
"""

from datetime import datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field

if TYPE_CHECKING:
    from services.auth.models.user import User


class UserCreate(BaseModel):
    """User creation request."""

    username: str = Field(min_length=3, max_length=50, description="Username; 3-50 characters")
    email: EmailStr = Field(description="Email address")
    password: str = Field(min_length=8, description="Initial password; at least 8 characters")


class UserResponse(BaseModel):
    """User info response."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID = Field(description="User ID (UUID)")
    username: str = Field(description="Username")
    email: str = Field(description="Email address")
    is_active: bool = Field(description="Whether the user is active")
    is_superuser: bool = Field(description="Whether the user is a superuser")
    totp_enabled: bool = Field(description="Whether TOTP two-factor authentication is enabled")
    created_at: datetime = Field(description="Creation time")
    updated_at: datetime = Field(description="Last updated time")

    @classmethod
    def from_user(cls, user: "User") -> dict[str, Any]:
        """Convert a User object into a response dict."""
        return cls.model_validate(user).model_dump()
