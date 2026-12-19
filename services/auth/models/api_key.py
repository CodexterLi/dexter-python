"""
API Key model

Stores user API Key credentials for programmatic API access.

Table: api_keys
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, String, Uuid, text
from sqlalchemy.orm import Mapped, mapped_column

from services.auth.models.base import Base, utc_now


class ApiKey(Base):
    """
    API Key table

    The plaintext key is used for lookup; the secret is stored only as a bcrypt hash.
    """

    __tablename__ = "api_keys"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        primary_key=True,
        default=uuid.uuid7,
        comment="Primary key (UUIDv7, application-generated)",
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        comment="Owning user",
    )
    name: Mapped[str] = mapped_column(String(50), nullable=False, comment="Key name (user-defined)")
    key: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, comment="API Key (dk_ prefix)")
    secret_hash: Mapped[str] = mapped_column(String(255), nullable=False, comment="bcrypt hash of the API Secret")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, comment="Whether enabled")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), comment="Expiration time")
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), comment="Last used time")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    __table_args__ = (
        # Only active keys are ever looked up by their key.
        Index("idx_api_keys_key", "key", postgresql_where=text("is_active = true")),
        Index("idx_api_keys_user_id", "user_id"),
        {"comment": "API Key table - programmatic API access credentials"},
    )
