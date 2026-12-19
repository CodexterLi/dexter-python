"""
Passkey model

Stores the WebAuthn credentials users sign in with.

Table: passkeys
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, LargeBinary, String, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from services.auth.models.base import Base, utc_now

# Longest label a user can give a passkey.
PASSKEY_NAME_MAX_LENGTH = 50


class Passkey(Base):
    """
    Passkeys table

    One row per WebAuthn credential. The credential ID is the lookup key at
    sign-in; the credential record holds the public key, the signature counter
    and the flags, never anything secret.
    """

    __tablename__ = "passkeys"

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
    name: Mapped[str] = mapped_column(
        String(PASSKEY_NAME_MAX_LENGTH), nullable=False, comment="Passkey name (user-defined)"
    )
    credential_id: Mapped[bytes] = mapped_column(
        LargeBinary, unique=True, nullable=False, comment="WebAuthn credential ID"
    )
    credential: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, comment="WebAuthn credential record: public key, signature counter and flags"
    )
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), comment="Last used time")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, comment="Creation time")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        comment="Update time",
    )

    __table_args__ = (
        Index("idx_passkeys_user_id", "user_id"),
        {"comment": "Passkeys table - WebAuthn credentials users sign in with"},
    )
