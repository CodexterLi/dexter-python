"""
User repository

Handles user-related database operations.
"""

from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import logger
from app.core.time import utc_now
from services.auth.models.user import User
from services.auth.schemas import UserCreate
from services.auth.security import encrypt_totp_secret, get_password_hash


class UserRepository:
    """
    User repository

    Handles user-related database operations.
    """

    def __init__(self, db: AsyncSession):
        """Initialize with a database session."""
        self.db = db

    async def get_by_username(self, username: str) -> User | None:
        """Get a user by username, or None if not found."""
        query = select(User).where(User.username == username)
        result = await self.db.execute(query)
        return result.scalar_one_or_none()

    async def get_by_email(self, email: str) -> User | None:
        """Get a user by email, or None if not found."""
        query = select(User).where(User.email == email)
        result = await self.db.execute(query)
        return result.scalar_one_or_none()

    async def get_by_id(self, user_id: UUID) -> User | None:
        """Get a user by ID."""
        query = select(User).where(User.id == user_id)
        result = await self.db.execute(query)
        return result.scalar_one_or_none()

    async def get_by_wallet_address(self, wallet_address: str) -> User | None:
        """Get a user by wallet address."""
        query = select(User).where(User.wallet_address == wallet_address.lower())
        result = await self.db.execute(query)
        return result.scalar_one_or_none()

    async def create_wallet_user(self, wallet_address: str) -> User:
        """
        Create a user from a wallet address (auto-registration)

        Wallet users get the abbreviated address as username, a placeholder email, and no password.
        """
        try:
            addr = wallet_address.lower()
            now = utc_now()

            user = User(
                username=f"{addr[:6]}...{addr[-4:]}",
                email=f"{addr}@wallet.local",
                wallet_address=addr,
                hashed_password=None,
                is_active=True,
                is_superuser=False,
                totp_enabled=False,
                created_at=now,
                updated_at=now,
            )

            self.db.add(user)
            await self.db.commit()
            await self.db.refresh(user)
            return user
        except Exception as e:
            await self.db.rollback()
            logger.error(f"Failed to create wallet user: {e!s}")
            raise

    async def create_user(self, user_data: UserCreate) -> User:
        """Create a user."""
        try:
            # Check whether the username already exists
            existing_user = await self.get_by_username(user_data.username)
            if existing_user:
                raise ValueError("Username already exists")

            # Check whether the email already exists
            existing_email = await self.get_by_email(user_data.email)
            if existing_email:
                raise ValueError("Email already exists")

            # Create the user
            hashed_password = get_password_hash(user_data.password)
            now = utc_now()

            user = User(
                username=user_data.username,
                email=user_data.email,
                hashed_password=hashed_password,
                is_active=True,
                is_superuser=False,
                totp_enabled=False,
                created_at=now,
                updated_at=now,
            )

            self.db.add(user)
            await self.db.commit()
            await self.db.refresh(user)

            return user
        except Exception as e:
            await self.db.rollback()
            logger.error(f"Failed to create user: {e!s}")
            raise

    async def update_last_login(self, user_id: UUID) -> None:
        """Update the user's last login time."""
        try:
            now = utc_now()

            query = update(User).where(User.id == user_id).values(last_login_at=now, updated_at=now)

            await self.db.execute(query)
            await self.db.commit()
        except Exception as e:
            await self.db.rollback()
            logger.error(f"Failed to update user last login time: {e!s}")
            raise

    async def setup_totp(self, user_id: UUID, totp_secret: str) -> None:
        """Set the TOTP secret: the plaintext secret is encrypted before storage."""
        try:
            # Encrypt the TOTP secret
            encrypted_secret = encrypt_totp_secret(totp_secret)

            current_time = utc_now()

            query = (
                update(User)
                .where(User.id == user_id)
                .values(
                    totp_secret=encrypted_secret,  # store the encrypted secret
                    updated_at=current_time,
                )
            )

            await self.db.execute(query)
            await self.db.commit()

            logger.info(f"TOTP secret stored encrypted for user {user_id}")
        except Exception as e:
            await self.db.rollback()
            logger.error(f"Failed to set TOTP secret: {e!s}")
            raise

    async def enable_totp(self, user_id: UUID) -> User:
        """Enable TOTP two-factor auth and return the updated user."""
        try:
            current_time = utc_now()

            query = (
                update(User)
                .where(User.id == user_id)
                .values(totp_enabled=True, updated_at=current_time)
                .returning(User)
            )

            result = await self.db.execute(query)
            user = result.scalar_one()
            await self.db.commit()

            return user
        except Exception as e:
            await self.db.rollback()
            logger.error(f"Failed to enable TOTP two-factor authentication: {e!s}")
            raise

    async def disable_totp(self, user_id: UUID) -> User:
        """Disable TOTP two-factor auth and return the updated user."""
        try:
            current_time = utc_now()

            query = (
                update(User)
                .where(User.id == user_id)
                .values(totp_enabled=False, totp_secret=None, updated_at=current_time)
                .returning(User)
            )

            result = await self.db.execute(query)
            user = result.scalar_one()
            await self.db.commit()

            return user
        except Exception as e:
            await self.db.rollback()
            logger.error(f"Failed to disable TOTP two-factor authentication: {e!s}")
            raise
