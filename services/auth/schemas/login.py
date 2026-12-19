"""
Login and token schemas
"""

from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    """Login request."""

    username: str = Field(description="Username")
    password: str = Field(description="Password")
    totp_code: str | None = Field(None, description="TOTP code; required when two-factor authentication is enabled")


class TokenResponse(BaseModel):
    """Token response."""

    token_type: str = Field("bearer", description="Token type")
    expires_in: int = Field(description="Access token lifetime in seconds")
