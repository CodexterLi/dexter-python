"""
API Key repository

Handles API Key database operations.
"""

from typing import Any, cast
from uuid import UUID

from sqlalchemy import CursorResult, delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import logger
from app.core.time import utc_now
from services.auth.models.api_key import ApiKey


class ApiKeyRepository:
    """API Key repository."""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def create(self, api_key: ApiKey) -> ApiKey:
        """Create an API Key."""
        try:
            self.db.add(api_key)
            await self.db.commit()
            await self.db.refresh(api_key)
            return api_key
        except Exception as e:
            await self.db.rollback()
            logger.error(f"Failed to create API Key: {e!s}")
            raise

    async def get_by_key(self, key: str) -> ApiKey | None:
        """Find by key (active keys only)."""
        query = select(ApiKey).where(ApiKey.key == key, ApiKey.is_active.is_(True))
        result = await self.db.execute(query)
        return result.scalar_one_or_none()

    async def list_by_user_id(self, user_id: UUID) -> list[ApiKey]:
        """List all API Keys owned by a user."""
        query = select(ApiKey).where(ApiKey.user_id == user_id).order_by(ApiKey.created_at.desc())
        result = await self.db.execute(query)
        return list(result.scalars().all())

    async def update_last_used(self, api_key_id: UUID) -> None:
        """Update the last-used timestamp."""
        try:
            now = utc_now()
            query = update(ApiKey).where(ApiKey.id == api_key_id).values(last_used_at=now)
            await self.db.execute(query)
            await self.db.commit()
        except Exception as e:
            await self.db.rollback()
            logger.error(f"Failed to update API Key last-used time: {e!s}")

    async def revoke(self, api_key_id: UUID, user_id: UUID) -> bool:
        """Revoke an API Key."""
        try:
            now = utc_now()
            query = (
                update(ApiKey)
                .where(ApiKey.id == api_key_id, ApiKey.user_id == user_id)
                .values(is_active=False, updated_at=now)
            )
            # A DML statement answers a CursorResult; the session's signature only says Result.
            result = cast("CursorResult[Any]", await self.db.execute(query))
            await self.db.commit()
            return result.rowcount > 0
        except Exception as e:
            await self.db.rollback()
            logger.error(f"Failed to revoke API Key: {e!s}")
            raise

    async def delete_key(self, api_key_id: UUID, user_id: UUID) -> bool:
        """Delete an API Key."""
        try:
            query = delete(ApiKey).where(ApiKey.id == api_key_id, ApiKey.user_id == user_id)
            # A DML statement answers a CursorResult; the session's signature only says Result.
            result = cast("CursorResult[Any]", await self.db.execute(query))
            await self.db.commit()
            return result.rowcount > 0
        except Exception as e:
            await self.db.rollback()
            logger.error(f"Failed to delete API Key: {e!s}")
            raise
