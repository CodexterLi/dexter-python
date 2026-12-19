"""
API Key Schema
"""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class CreateApiKeyRequest(BaseModel):
    """Create API Key request."""

    name: str = Field(min_length=1, max_length=50, description="API Key name")
    expires_in: int | None = Field(None, description="Expiration time in seconds; omit for no expiration")


class CreateApiKeyResponse(BaseModel):
    """Create API Key response (includes the plaintext secret, returned only once)."""

    id: UUID = Field(description="API Key ID (UUID)")
    name: str = Field(description="API Key name")
    key: str = Field(description="API Key public identifier")
    secret: str = Field(description="Plaintext API Key secret; returned only once at creation")
    expires_at: datetime | None = Field(None, description="Expiration time; absent when the key never expires")
    created_at: datetime = Field(description="Creation time")


class ApiKeyResponse(BaseModel):
    """API Key list item."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID = Field(description="API Key ID (UUID)")
    name: str = Field(description="API Key name")
    key: str = Field(description="API Key public identifier")
    is_active: bool = Field(description="Whether the API Key is active")
    expires_at: datetime | None = Field(None, description="Expiration time; absent when the key never expires")
    last_used_at: datetime | None = Field(None, description="Last used time; absent until the key is first used")
    created_at: datetime = Field(description="Creation time")
