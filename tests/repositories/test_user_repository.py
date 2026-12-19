"""The user repository against a real PostgreSQL (see conftest.py)."""

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import settings
from services.auth.models.user import User
from services.auth.repositories.user_repository import UserRepository
from services.auth.schemas import UserCreate
from services.auth.security import verify_password
from services.auth.security.totp import decrypt_totp_secret

from .conftest import new_wallet_address


@pytest.mark.asyncio
async def test_a_wallet_user_round_trips(db: AsyncSession) -> None:
    repository = UserRepository(db)
    address = "0xAbCdEf0000000000000000000000000000001234"

    created = await repository.create_wallet_user(address)

    assert created.id is not None and created.created_at is not None
    # Stored lower-cased, with a readable name and no password.
    assert created.wallet_address == address.lower()
    assert created.username == "0xabcd...1234"
    assert created.hashed_password is None
    assert created.is_active and not created.is_superuser and not created.totp_enabled
    assert created.last_login_at is None

    by_id = await repository.get_by_id(created.id)
    assert by_id is not None and by_id.wallet_address == address.lower()
    # The address is looked up in any case.
    by_wallet = await repository.get_by_wallet_address(address.upper().replace("0X", "0x"))
    assert by_wallet is not None and by_wallet.id == created.id


@pytest.mark.asyncio
async def test_lookups_of_what_is_not_there_return_none(db: AsyncSession) -> None:
    repository = UserRepository(db)

    assert await repository.get_by_id(uuid.uuid7()) is None
    assert await repository.get_by_wallet_address(new_wallet_address()) is None
    assert await repository.get_by_username("nobody") is None
    assert await repository.get_by_email("nobody@example.com") is None


@pytest.mark.asyncio
async def test_a_wallet_is_registered_once(db: AsyncSession, user: User) -> None:
    repository = UserRepository(db)
    # Read before the failure: the rollback it causes expires every loaded object.
    user_id, wallet_address = user.id, user.wallet_address

    with pytest.raises(IntegrityError):
        await repository.create_wallet_user(wallet_address)

    # The failed insert was rolled back: the session still works.
    assert await repository.get_by_id(user_id) is not None
    count = await db.scalar(text("SELECT count(*) FROM users"))
    assert count == 1


@pytest.mark.asyncio
async def test_update_last_login(db: AsyncSession, user: User) -> None:
    repository = UserRepository(db)

    await repository.update_last_login(user.id)

    await db.refresh(user)
    assert user.last_login_at is not None and user.last_login_at >= user.created_at


@pytest.mark.asyncio
async def test_a_password_user_is_stored_hashed_and_unique(db: AsyncSession) -> None:
    repository = UserRepository(db)
    data = UserCreate(username="alice", email="alice@example.com", password="correct horse battery")

    created = await repository.create_user(data)

    assert created.hashed_password != data.password
    assert verify_password(data.password, created.hashed_password)
    found = await repository.get_by_username("alice")
    assert found is not None and found.id == created.id
    assert (await repository.get_by_email("alice@example.com")).id == created.id

    with pytest.raises(ValueError, match="Username already exists"):
        await repository.create_user(data)
    other_name = UserCreate(username="alice2", email="alice@example.com", password="correct horse battery")
    with pytest.raises(ValueError, match="Email already exists"):
        await repository.create_user(other_name)


@pytest.mark.asyncio
async def test_the_totp_secret_is_stored_encrypted(
    db: AsyncSession, user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "SECRET_KEY", "k" * 32)
    repository = UserRepository(db)
    secret = "JBSWY3DPEHPK3PXP"

    await repository.setup_totp(user.id, secret)

    stored = await db.scalar(text("SELECT totp_secret FROM users WHERE id = :id"), {"id": user.id})
    assert stored and secret not in stored
    assert decrypt_totp_secret(stored) == secret

    enabled = await repository.enable_totp(user.id)
    assert enabled.totp_enabled

    # Switching it off forgets the secret as well.
    disabled = await repository.disable_totp(user.id)
    assert not disabled.totp_enabled and disabled.totp_secret is None
