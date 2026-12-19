"""
TOTP two-factor authentication schemas
"""

from pydantic import BaseModel, Field


class TOTPVerifyRequest(BaseModel):
    """TOTP verification request."""

    totp_code: str = Field(min_length=6, max_length=6, description="6-digit TOTP code")


class TOTPSetupResponse(BaseModel):
    """TOTP setup response."""

    secret: str = Field(description="Plaintext TOTP secret; used only for initial setup")
    uri: str = Field(description="otpauth URI for authenticator apps")
