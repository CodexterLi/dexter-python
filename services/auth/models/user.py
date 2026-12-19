"""
User model

Core user table storing basic profile and authentication data.

Table: users
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Index, String, Uuid, text
from sqlalchemy.orm import Mapped, mapped_column

from services.auth.models.base import Base, utc_now


class User(Base):
    """
    Core user table

    Stores basic profile and authentication data, including:
    - Profile: username, email
    - Auth: password hash, TOTP settings (secret encrypted at rest)
    - Flags: active, superuser
    - Timestamps: created / updated / last login
    """

    __tablename__ = "users"

    # Primary key
    id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        primary_key=True,
        default=uuid.uuid7,
        comment="Primary key (UUIDv7, application-generated)",
    )

    # Basic info
    username: Mapped[str] = mapped_column(
        String(50),
        unique=True,
        nullable=False,
        comment="Username",
    )
    email: Mapped[str] = mapped_column(
        String(255),
        unique=True,
        nullable=False,
        comment="Email",
    )
    wallet_address: Mapped[str | None] = mapped_column(
        String(42),
        unique=True,
        comment="Wallet address (EVM, lowercase)",
    )

    # Auth info
    hashed_password: Mapped[str | None] = mapped_column(
        String(255),
        comment="Password hash (nullable for wallet users)",
    )

    # Status flags
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        comment="Whether active",
    )
    is_superuser: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        comment="Whether superuser",
    )

    # TOTP two-factor authentication
    totp_secret: Mapped[str | None] = mapped_column(
        String(255),
        comment="TOTP secret (stored encrypted)",
    )
    totp_enabled: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        comment="Whether two-factor auth is enabled",
    )

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
    )
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        # Indexes
        Index("idx_users_username", "username"),
        Index("idx_users_email", "email"),
        Index(
            "idx_users_wallet_address",
            "wallet_address",
            unique=True,
            postgresql_where=text("wallet_address IS NOT NULL"),
        ),
        # Table comment
        {"comment": "Core users table - password login + wallet login"},
    )
