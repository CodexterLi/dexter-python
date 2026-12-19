"""The API key repository against a real PostgreSQL (see conftest.py)."""

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import utc_now
from services.auth.models.api_key import ApiKey
from services.auth.models.user import User
from services.auth.repositories.api_key_repository import ApiKeyRepository
from services.auth.repositories.user_repository import UserRepository

from .conftest import new_wallet_address


def _key(user_id: uuid.UUID, name: str = "ci", **fields: object) -> ApiKey:
    return ApiKey(
        user_id=user_id,
        name=name,
        key=f"dk_{uuid.uuid4().hex}",
        secret_hash="$2b$12$not-a-real-hash",
        is_active=True,
        **fields,
    )


@pytest.mark.asyncio
async def test_a_key_round_trips(db: AsyncSession, user: User) -> None:
    repository = ApiKeyRepository(db)
    # PostgreSQL keeps microseconds: an expiry is compared at that precision.
    expiry = (utc_now() + timedelta(days=1)).replace(microsecond=0)

    created = await repository.create(_key(user.id, expires_at=expiry))
    never_expiring = await repository.create(_key(user.id))

    assert created.id is not None and created.created_at is not None
    found = await repository.get_by_key(created.key)
    assert found is not None
    assert (found.id, found.user_id, found.name, found.secret_hash) == (
        created.id,
        user.id,
        "ci",
        "$2b$12$not-a-real-hash",
    )
    assert found.is_active and found.expires_at == expiry and found.last_used_at is None
    assert (await repository.get_by_key(never_expiring.key)).expires_at is None


@pytest.mark.asyncio
async def test_get_by_key_finds_only_active_keys(db: AsyncSession, user: User) -> None:
    repository = ApiKeyRepository(db)
    key = await repository.create(_key(user.id))

    assert await repository.get_by_key("dk_unknown") is None

    assert await repository.revoke(key.id, user.id) is True
    # A revoked key no longer authenticates anyone.
    assert await repository.get_by_key(key.key) is None


@pytest.mark.asyncio
async def test_list_by_user_id(db: AsyncSession, user: User) -> None:
    repository = ApiKeyRepository(db)
    other = await UserRepository(db).create_wallet_user(new_wallet_address())

    assert await repository.list_by_user_id(user.id) == []

    first = await repository.create(_key(user.id, "first"))
    second = await repository.create(_key(user.id, "second"))
    await repository.create(_key(other.id, "someone else's"))
    await repository.revoke(first.id, user.id)

    keys = await repository.list_by_user_id(user.id)

    # Newest first, the user's own only, revoked ones included.
    assert [key.id for key in keys] == [second.id, first.id]
    assert keys[1].is_active is False


@pytest.mark.asyncio
async def test_update_last_used(db: AsyncSession, user: User) -> None:
    repository = ApiKeyRepository(db)
    key = await repository.create(_key(user.id))

    await repository.update_last_used(key.id)

    await db.refresh(key)
    assert key.last_used_at is not None


@pytest.mark.asyncio
async def test_only_the_owner_revokes_and_deletes(db: AsyncSession, user: User) -> None:
    """Both name the owner as well as the key: one user can never touch another's."""
    repository = ApiKeyRepository(db)
    other = await UserRepository(db).create_wallet_user(new_wallet_address())
    key = await repository.create(_key(user.id))

    assert await repository.revoke(key.id, other.id) is False
    assert await repository.delete_key(key.id, other.id) is False
    assert await repository.get_by_key(key.key) is not None

    assert await repository.delete_key(key.id, user.id) is True
    assert await repository.delete_key(key.id, user.id) is False
    assert await repository.list_by_user_id(user.id) == []


@pytest.mark.asyncio
async def test_a_key_string_is_stored_once(db: AsyncSession, user: User) -> None:
    """The key string is what a request presents: two rows must never share one."""
    repository = ApiKeyRepository(db)
    key = await repository.create(_key(user.id))
    duplicate = _key(user.id, "copy")
    duplicate.key = key.key

    with pytest.raises(IntegrityError):
        await repository.create(duplicate)


@pytest.mark.asyncio
async def test_keys_go_with_their_user(db: AsyncSession, user: User) -> None:
    """Keys belong to their user: the schema removes them with the account."""
    repository = ApiKeyRepository(db)
    key = await repository.create(_key(user.id))

    await db.execute(text("DELETE FROM users WHERE id = :id"), {"id": user.id})
    await db.commit()

    assert await repository.get_by_key(key.key) is None
