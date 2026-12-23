"""
Passkey (WebAuthn) schemas
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from services.auth.models.passkey import PASSKEY_NAME_MAX_LENGTH


class PasskeyOptionsResponse(BaseModel):
    """WebAuthn options for a registration or sign-in ceremony."""

    # WebAuthn's own member name: the browser passes this object to
    # PublicKeyCredential.parseCreationOptionsFromJSON / parseRequestOptionsFromJSON.
    publicKey: dict[str, Any] = Field(description="WebAuthn options in their JSON form")  # noqa: N815


class RegisterPasskeyRequest(BaseModel):
    """Passkey registration request."""

    name: str | None = Field(
        None, max_length=PASSKEY_NAME_MAX_LENGTH, description="Label to tell the passkey apart; optional"
    )
    credential: dict[str, Any] = Field(description="The browser's credential.toJSON() of the created passkey")


class PasskeySignInRequest(BaseModel):
    """Passkey sign-in request."""

    credential: dict[str, Any] = Field(description="The browser's credential.toJSON() of the assertion")


class PasskeyResponse(BaseModel):
    """One passkey of the current user. Never carries credential material."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID = Field(description="Passkey ID (UUID)")
    name: str = Field(description="Label the user gave the passkey")
    created_at: datetime = Field(description="Creation time")
    last_used_at: datetime | None = Field(None, description="Last sign-in with the passkey; absent until first used")


class PasskeyLoginResponse(BaseModel):
    """Passkey sign-in response."""

    user_id: UUID = Field(description="Logged-in user ID (UUID)")
    wallet_address: str | None = Field(None, description="The user's wallet address; absent when the account has none")
