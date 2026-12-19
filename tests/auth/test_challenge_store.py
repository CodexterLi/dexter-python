"""The store of pending wallet sign-in messages: each one is answered at most once."""

import asyncio
from datetime import timedelta

import pytest
import time_machine
from fakeredis import FakeAsyncRedis

from services.auth.redis_keys import AuthKeys
from services.auth.services.challenges import CHALLENGE_WALLET_SIGN_IN as WALLET
from services.auth.services.challenges import ChallengeStore

TTL = timedelta(minutes=1)


@pytest.fixture
def store(redis: FakeAsyncRedis) -> ChallengeStore:
    return ChallengeStore(redis)


def test_challenge_key_keeps_its_layout() -> None:
    assert AuthKeys.challenge("wallet", "0f3a9c5d") == "dexter:auth:challenge:wallet:0f3a9c5d"
    assert WALLET == "wallet"


@pytest.mark.asyncio
async def test_put_stores_the_message_until_the_ttl_passes(store: ChallengeStore, redis: FakeAsyncRedis) -> None:
    await store.put(WALLET, "nonce-1", "message", TTL)

    assert await redis.pttl(AuthKeys.challenge(WALLET, "nonce-1")) == 60_000


@pytest.mark.asyncio
async def test_take_is_single_use(store: ChallengeStore) -> None:
    await store.put(WALLET, "nonce-1", "message", TTL)

    assert await store.take(WALLET, "nonce-1") == "message"
    assert await store.take(WALLET, "nonce-1") is None


@pytest.mark.asyncio
async def test_take_finds_nothing_under_another_nonce_or_after_expiry(
    store: ChallengeStore, clock: time_machine.Traveller
) -> None:
    await store.put(WALLET, "nonce-1", "message", TTL)

    assert await store.take(WALLET, "nonce-2") is None
    # Kinds do not share IDs: a wallet nonce cannot answer another flow.
    assert await store.take("passkey_login", "nonce-1") is None

    clock.shift(TTL + timedelta(seconds=1))
    assert await store.take(WALLET, "nonce-1") is None


@pytest.mark.asyncio
async def test_of_concurrent_takes_one_wins(interleaving_redis: FakeAsyncRedis) -> None:
    # Of many requests answering one challenge at the same moment, one gets it.
    store = ChallengeStore(interleaving_redis)
    await store.put(WALLET, "nonce-1", "message", TTL)

    taken = await asyncio.gather(*(store.take(WALLET, "nonce-1") for _ in range(16)))

    assert [value for value in taken if value is not None] == ["message"]
