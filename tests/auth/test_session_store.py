"""The session store against an in-memory Redis: what a session is, how it rotates and how it ends."""

import asyncio
import uuid
from datetime import timedelta

import pytest
import time_machine
from fakeredis import FakeAsyncRedis

from app.db.redis_keys import SessionKeys
from services.auth.redis_keys import UserKeys
from services.auth.services.exceptions import RefreshTokenReusedException, SessionNotFoundException
from services.auth.services.sessions import REFRESH_REUSE_GRACE, Session, SessionStore

SESSION_TTL = timedelta(hours=24)
SESSION_TTL_MS = 24 * 3600 * 1000


def _new_session(user_id: uuid.UUID) -> Session:
    return Session(id=uuid.uuid7(), user_id=user_id, refresh_id="refresh-1")


async def _created(store: SessionStore, user_id: uuid.UUID | None = None) -> Session:
    session = _new_session(user_id or uuid.uuid7())
    await store.create(session, SESSION_TTL)
    return session


@pytest.fixture
def store(redis: FakeAsyncRedis) -> SessionStore:
    return SessionStore(redis)


def test_session_keys_keep_their_layout() -> None:
    # Stored keys are a persisted contract: renaming one orphans every live session.
    session_id = uuid.UUID("0198f2b5-10aa-7c55-b0d3-4e6f8a1c2d33")
    user_id = uuid.UUID("0198f2b4-6b00-7a11-8c42-1d5e7f9a0b21")

    assert SessionKeys.session(session_id) == "dexter:auth:session:0198f2b5-10aa-7c55-b0d3-4e6f8a1c2d33"
    assert SessionKeys.session_prefix() == "dexter:auth:session:"
    assert UserKeys.sessions(user_id) == "dexter:user:sessions:0198f2b4-6b00-7a11-8c42-1d5e7f9a0b21"


@pytest.mark.asyncio
async def test_create_and_get(store: SessionStore, redis: FakeAsyncRedis) -> None:
    session = await _created(store)

    assert await store.get(session.id) == session
    assert await redis.pttl(SessionKeys.session(session.id)) == SESSION_TTL_MS


@pytest.mark.asyncio
async def test_get_returns_none_for_an_unknown_or_expired_session(
    store: SessionStore, clock: time_machine.Traveller
) -> None:
    assert await store.get(uuid.uuid7()) is None

    # A session ends on its own when it is never refreshed.
    session = await _created(store)
    clock.shift(SESSION_TTL - timedelta(seconds=1))
    assert await store.get(session.id) == session
    clock.shift(timedelta(seconds=2))
    assert await store.get(session.id) is None


@pytest.mark.asyncio
async def test_rotate_exchanges_the_refresh_id_and_extends_the_session(
    store: SessionStore, redis: FakeAsyncRedis, clock: time_machine.Traveller
) -> None:
    session = await _created(store)

    # 1. The current refresh ID is exchanged for the next one, and the session lives on.
    clock.shift(SESSION_TTL / 2)
    current = await store.rotate(session.id, session.user_id, "refresh-1", "refresh-2", SESSION_TTL)

    assert current == "refresh-2"
    assert await redis.pttl(SessionKeys.session(session.id)) == SESSION_TTL_MS
    assert (await store.get(session.id)).refresh_id == "refresh-2"

    # 2. A request that lost the race still holds the replaced ID: it joins the
    # rotation that already happened instead of starting another one.
    clock.shift(REFRESH_REUSE_GRACE - timedelta(seconds=1))
    current = await store.rotate(session.id, session.user_id, "refresh-1", "refresh-3", SESSION_TTL)

    assert current == "refresh-2"
    assert (await store.get(session.id)).refresh_id == "refresh-2"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("presented", "wait"),
    [
        pytest.param("refresh-1", REFRESH_REUSE_GRACE + timedelta(seconds=1), id="replaced-id-after-the-grace-period"),
        pytest.param("refresh-0", timedelta(0), id="id-the-session-never-issued"),
    ],
)
async def test_rotate_with_a_reused_refresh_id_revokes_the_session(
    store: SessionStore, clock: time_machine.Traveller, presented: str, wait: timedelta
) -> None:
    session = await _created(store)
    await store.rotate(session.id, session.user_id, "refresh-1", "refresh-2", SESSION_TTL)
    clock.shift(wait)

    with pytest.raises(RefreshTokenReusedException):
        await store.rotate(session.id, session.user_id, presented, "refresh-3", SESSION_TTL)

    # Whoever holds the current token is logged out too: the session cannot be trusted any more.
    assert await store.get(session.id) is None
    with pytest.raises(SessionNotFoundException):
        await store.rotate(session.id, session.user_id, "refresh-2", "refresh-3", SESSION_TTL)


@pytest.mark.asyncio
async def test_rotate_of_an_unknown_session_is_not_found(store: SessionStore) -> None:
    with pytest.raises(SessionNotFoundException):
        await store.rotate(uuid.uuid7(), uuid.uuid7(), "refresh-1", "refresh-2", SESSION_TTL)


@pytest.mark.asyncio
async def test_concurrent_rotations_agree_on_one_refresh_id(interleaving_redis: FakeAsyncRedis) -> None:
    # Of many simultaneous refreshes exactly one rotates and all of them end up with the same ID.
    store = SessionStore(interleaving_redis)
    session = await _created(store)

    results = await asyncio.gather(
        *(store.rotate(session.id, session.user_id, "refresh-1", f"next-{i}", SESSION_TTL) for i in range(16))
    )

    assert len(set(results)) == 1, f"callers were issued different refresh IDs: {sorted(set(results))}"
    assert (await store.get(session.id)).refresh_id == results[0]


@pytest.mark.asyncio
async def test_delete_ends_one_session(store: SessionStore, redis: FakeAsyncRedis) -> None:
    user_id = uuid.uuid7()
    ended, kept = await _created(store, user_id), await _created(store, user_id)

    await store.delete(user_id, ended.id)
    # Deleting again is not an error: logout must be repeatable.
    await store.delete(user_id, ended.id)

    assert await store.get(ended.id) is None
    assert await store.get(kept.id) == kept
    assert await redis.zrange(UserKeys.sessions(user_id), 0, -1) == [str(kept.id).encode()]


@pytest.mark.asyncio
async def test_delete_by_user_ends_every_session_of_that_user(store: SessionStore, redis: FakeAsyncRedis) -> None:
    user_id = uuid.uuid7()
    first, second = await _created(store, user_id), await _created(store, user_id)
    others = await _created(store)

    assert await store.delete_by_user(user_id) == 2

    assert await store.get(first.id) is None
    assert await store.get(second.id) is None
    assert await store.get(others.id) == others
    assert not await redis.exists(UserKeys.sessions(user_id))
    assert await store.delete_by_user(user_id) == 0


@pytest.mark.asyncio
async def test_index_drops_sessions_that_expired_on_their_own(
    store: SessionStore, redis: FakeAsyncRedis, clock: time_machine.Traveller
) -> None:
    # Keeps the per-user index from growing with every login a user ever made.
    user_id = uuid.uuid7()
    old = await _created(store, user_id)
    clock.shift(SESSION_TTL - timedelta(minutes=1))
    recent = await _created(store, user_id)

    clock.shift(timedelta(minutes=2))  # the old session has expired, the recent one has not
    newest = await _created(store, user_id)

    members = await redis.zrange(UserKeys.sessions(user_id), 0, -1)
    assert sorted(members) == sorted([str(recent.id).encode(), str(newest.id).encode()])
    assert await store.get(old.id) is None
