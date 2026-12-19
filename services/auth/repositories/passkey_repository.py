"""
Passkey repository

Handles passkey-related database operations. It never commits: the service that
calls it owns the transaction.
"""

from datetime import datetime
from typing import Any, cast
from uuid import UUID

from sqlalchemy import CursorResult, delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictException
from services.auth.models.passkey import Passkey

# PostgreSQL's SQLSTATE for a violated unique constraint.
_UNIQUE_VIOLATION = "23505"


class PasskeyRepository:
    """Passkey repository."""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def create(self, passkey: Passkey) -> Passkey:
        """Store a new passkey.

        Raises:
            ConflictException: the credential ID is already registered.
        """
        self.db.add(passkey)
        try:
            await self.db.flush()
        except IntegrityError as e:
            await self.db.rollback()
            if getattr(e.orig, "sqlstate", None) == _UNIQUE_VIOLATION:
                raise ConflictException("This passkey is already registered") from e
            raise
        return passkey

    async def get_by_credential_id(self, credential_id: bytes) -> Passkey | None:
        """Get the passkey of a WebAuthn credential ID, or None if nobody registered it."""
        result = await self.db.execute(select(Passkey).where(Passkey.credential_id == credential_id))
        return result.scalar_one_or_none()

    async def list_by_user_id(self, user_id: UUID) -> list[Passkey]:
        """List the passkeys of a user, newest first."""
        query = select(Passkey).where(Passkey.user_id == user_id).order_by(Passkey.created_at.desc())
        result = await self.db.execute(query)
        return list(result.scalars().all())

    async def update_usage(self, passkey_id: UUID, credential: dict[str, Any], used_at: datetime) -> None:
        """Store the credential record a sign-in produced (new counter and flags) and when it happened."""
        await self.db.execute(
            update(Passkey).where(Passkey.id == passkey_id).values(credential=credential, last_used_at=used_at)
        )

    async def delete(self, passkey_id: UUID, user_id: UUID) -> bool:
        """Delete a passkey of a user; False when the user has no such passkey."""
        # A DML statement answers a CursorResult; the session's signature only says Result.
        statement = delete(Passkey).where(Passkey.id == passkey_id, Passkey.user_id == user_id)
        result = cast("CursorResult[Any]", await self.db.execute(statement))
        return result.rowcount > 0
