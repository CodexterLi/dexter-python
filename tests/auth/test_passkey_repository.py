"""The passkey repository's statements, checked without a database: what they filter on and how errors map."""

import uuid
from typing import Any

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError

from app.core.exceptions import ConflictException
from app.core.time import utc_now
from services.auth.models.passkey import Passkey
from services.auth.repositories.passkey_repository import PasskeyRepository


class _Result:
    rowcount = 1

    def scalar_one_or_none(self) -> None:
        return None

    def scalars(self) -> "_Result":
        return self

    def all(self) -> list[Any]:
        return []


class CapturingSession:
    """Stands in for the database session: records the statements instead of running them."""

    def __init__(self, flush_error: Exception | None = None) -> None:
        self.statements: list[Any] = []
        self.added: list[Any] = []
        self.rolled_back = False
        self.committed = False
        self._flush_error = flush_error

    async def execute(self, statement: Any) -> _Result:
        self.statements.append(statement)
        return _Result()

    def add(self, instance: Any) -> None:
        self.added.append(instance)

    async def flush(self) -> None:
        if self._flush_error is not None:
            raise self._flush_error

    async def rollback(self) -> None:
        self.rolled_back = True

    async def commit(self) -> None:
        self.committed = True


def _sql(session: CapturingSession) -> tuple[str, dict[str, Any]]:
    """The one statement a call issued, as PostgreSQL text with its parameters."""
    (statement,) = session.statements
    compiled = statement.compile(dialect=postgresql.dialect())
    return " ".join(str(compiled).split()), compiled.params


class _DriverError(Exception):
    def __init__(self, sqlstate: str) -> None:
        self.sqlstate = sqlstate


@pytest.mark.asyncio
async def test_delete_only_removes_a_passkey_of_that_user() -> None:
    session = CapturingSession()
    passkey_id, user_id = uuid.uuid7(), uuid.uuid7()

    assert await PasskeyRepository(session).delete(passkey_id, user_id) is True

    sql, params = _sql(session)
    assert sql.startswith("DELETE FROM passkeys WHERE ")
    # Both conditions: the ID alone would let one user delete another's passkey.
    assert "passkeys.id = " in sql and " AND passkeys.user_id = " in sql
    assert set(params.values()) == {passkey_id, user_id}


@pytest.mark.asyncio
async def test_lookups_filter_on_what_they_are_given() -> None:
    credential_id, user_id = b"credential-id", uuid.uuid7()

    by_credential = CapturingSession()
    await PasskeyRepository(by_credential).get_by_credential_id(credential_id)
    sql, params = _sql(by_credential)
    assert "FROM passkeys WHERE passkeys.credential_id = " in sql
    assert list(params.values()) == [credential_id]

    by_user = CapturingSession()
    await PasskeyRepository(by_user).list_by_user_id(user_id)
    sql, params = _sql(by_user)
    assert "FROM passkeys WHERE passkeys.user_id = " in sql
    assert sql.endswith("ORDER BY passkeys.created_at DESC")
    assert list(params.values()) == [user_id]


@pytest.mark.asyncio
async def test_update_usage_writes_the_record_and_the_time_of_one_passkey() -> None:
    session = CapturingSession()
    passkey_id, used_at = uuid.uuid7(), utc_now()

    await PasskeyRepository(session).update_usage(passkey_id, {"sign_count": 3}, used_at)

    sql, params = _sql(session)
    assert sql.startswith("UPDATE passkeys SET ")
    assert "credential=" in sql and "last_used_at=" in sql
    assert sql.split(" WHERE ")[1].startswith("passkeys.id = ")
    assert {"sign_count": 3} in params.values() and passkey_id in params.values() and used_at in params.values()
    # The repository never commits: the service owns the transaction.
    assert not session.committed


@pytest.mark.asyncio
async def test_create_maps_a_duplicate_credential_to_a_conflict_and_nothing_else() -> None:
    passkey = Passkey(user_id=uuid.uuid7(), name="Passkey", credential_id=b"id", credential={})

    duplicate = CapturingSession(flush_error=IntegrityError("INSERT", {}, _DriverError("23505")))
    with pytest.raises(ConflictException, match="already registered"):
        await PasskeyRepository(duplicate).create(passkey)
    assert duplicate.rolled_back

    # Another integrity failure (a user that no longer exists) is not "already registered".
    orphan = CapturingSession(flush_error=IntegrityError("INSERT", {}, _DriverError("23503")))
    with pytest.raises(IntegrityError):
        await PasskeyRepository(orphan).create(passkey)

    stored = CapturingSession()
    assert await PasskeyRepository(stored).create(passkey) is passkey
    assert stored.added == [passkey] and not stored.committed
