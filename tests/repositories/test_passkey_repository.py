"""The passkey repository against a real PostgreSQL (see conftest.py).

tests/auth/test_passkey_repository.py checks the statements it issues without
a database; these tests check what the database makes of them.
"""

import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictException
from app.core.time import utc_now
from services.auth.models.passkey import Passkey
from services.auth.models.user import User
from services.auth.repositories.passkey_repository import PasskeyRepository
from services.auth.repositories.user_repository import UserRepository

from .conftest import new_wallet_address

RECORD = {"public_key": "cHVibGlj", "authenticator": {"sign_count": 0}}


def _passkey(user_id: uuid.UUID, name: str = "MacBook") -> Passkey:
    return Passkey(user_id=user_id, name=name, credential_id=uuid.uuid4().bytes, credential=dict(RECORD))


async def _store(db: AsyncSession, passkey: Passkey) -> Passkey:
    """Create a passkey as a service does: the repository flushes, the caller commits."""
    created = await PasskeyRepository(db).create(passkey)
    await db.commit()
    return created


@pytest.mark.asyncio
async def test_a_passkey_round_trips(db: AsyncSession, user: User) -> None:
    repository = PasskeyRepository(db)

    created = await _store(db, _passkey(user.id))

    assert created.id is not None and created.created_at is not None
    found = await repository.get_by_credential_id(created.credential_id)
    assert found is not None
    assert (found.id, found.user_id, found.name) == (created.id, user.id, "MacBook")
    # The record is stored as JSONB and comes back as the same document.
    assert found.credential == RECORD
    assert found.last_used_at is None


@pytest.mark.asyncio
async def test_a_credential_is_registered_once_even_by_another_user(db: AsyncSession, user: User) -> None:
    repository = PasskeyRepository(db)
    other = await UserRepository(db).create_wallet_user(new_wallet_address())
    existing = await _store(db, _passkey(user.id))
    # Read before the failure: the rollback it causes expires every loaded object.
    other_id = other.id
    duplicate = _passkey(other_id, "copy")
    duplicate.credential_id = existing.credential_id

    with pytest.raises(ConflictException, match="already registered"):
        await repository.create(duplicate)

    # The refused insert was rolled back: the session still works, and nothing was stored.
    assert await repository.list_by_user_id(other_id) == []


@pytest.mark.asyncio
async def test_an_unknown_credential_is_none(db: AsyncSession) -> None:
    assert await PasskeyRepository(db).get_by_credential_id(b"nobody") is None


@pytest.mark.asyncio
async def test_list_by_user_id(db: AsyncSession, user: User) -> None:
    repository = PasskeyRepository(db)
    other = await UserRepository(db).create_wallet_user(new_wallet_address())

    assert await repository.list_by_user_id(user.id) == []

    first = await _store(db, _passkey(user.id, "first"))
    second = await _store(db, _passkey(user.id, "second"))
    await _store(db, _passkey(other.id, "someone else's"))

    # Newest first, the user's own only.
    assert [p.id for p in await repository.list_by_user_id(user.id)] == [second.id, first.id]


@pytest.mark.asyncio
async def test_update_usage_replaces_the_record_and_keeps_the_time(db: AsyncSession, user: User) -> None:
    repository = PasskeyRepository(db)
    passkey = await _store(db, _passkey(user.id))
    record = {"public_key": "cHVibGlj", "authenticator": {"sign_count": 7}}
    used_at = utc_now().replace(microsecond=0)

    await repository.update_usage(passkey.id, record, used_at)
    await db.commit()

    await db.refresh(passkey)
    assert passkey.credential == record
    assert passkey.last_used_at == used_at


@pytest.mark.asyncio
async def test_only_the_owner_deletes(db: AsyncSession, user: User) -> None:
    repository = PasskeyRepository(db)
    other = await UserRepository(db).create_wallet_user(new_wallet_address())
    passkey = await _store(db, _passkey(user.id))

    assert await repository.delete(passkey.id, other.id) is False
    assert await repository.get_by_credential_id(passkey.credential_id) is not None

    assert await repository.delete(passkey.id, user.id) is True
    await db.commit()
    assert await repository.get_by_credential_id(passkey.credential_id) is None


@pytest.mark.asyncio
async def test_the_repository_leaves_the_transaction_to_its_caller(db: AsyncSession, user: User) -> None:
    """It never commits: a service that fails later takes the passkey back with it."""
    repository = PasskeyRepository(db)
    passkey = _passkey(user.id)

    await repository.create(passkey)
    await db.rollback()

    assert await repository.get_by_credential_id(passkey.credential_id) is None
