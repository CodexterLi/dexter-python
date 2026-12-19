"""Sessions at the service level: a token is only as good as the session it names."""

import uuid
from collections.abc import Callable
from datetime import timedelta

import fakeredis
import jwt
import pytest
import time_machine
from eth_account.signers.local import LocalAccount
from redis.exceptions import ConnectionError as RedisConnectionError

from app.core.security.jwt import TOKEN_TYPE_ACCESS, TOKEN_TYPE_REFRESH
from app.core.security.token_keys import generate_private_key
from services.auth.models.user import User
from services.auth.security.tokens import TokenSigner, create_access_token, create_refresh_token, get_token_keys
from services.auth.services import AuthService, InvalidTokenException
from services.auth.services.sessions import REFRESH_REUSE_GRACE

from .helpers import (
    ACCESS_TOKEN_MINUTES,
    PASSWORD,
    REFRESH_TOKEN_DAYS,
    FakeUserRepository,
    claims_of,
    foreign_token,
    new_wallet,
    password_user,
    session_count,
    sign_message,
)

REFRESH_LIFETIME = timedelta(days=REFRESH_TOKEN_DAYS)

# Builds a token to present, given the user and the tokens of their live session.
TokenFactory = Callable[[User, dict], str]


def _session_id(tokens: dict) -> uuid.UUID:
    return uuid.UUID(claims_of(tokens["access_token"])["sid"])


@pytest.fixture
def alice(users: FakeUserRepository) -> User:
    user = password_user("alice")
    users.users[user.id] = user
    return user


async def _login(service: AuthService, user: User) -> dict:
    """Log a password user in; returns the tokens of the new session."""
    _user, tokens = await service.login(user.username, PASSWORD)
    return tokens


async def _wallet_login(service: AuthService, wallet: LocalAccount) -> tuple[User, dict]:
    """Take a wallet through the whole sign-in flow."""
    _nonce, message = await service.get_wallet_nonce(wallet.address)
    return await service.wallet_login(wallet.address, sign_message(wallet, message), message)


# ============ Every login starts a session ============


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["password", "wallet"])
async def test_tokens_name_their_session(
    service: AuthService, redis: fakeredis.FakeAsyncRedis, alice: User, how: str
) -> None:
    # Pins the claims the session mechanism relies on: both tokens carry the
    # session, only the refresh token an ID.
    if how == "password":
        tokens = await _login(service, alice)
    else:
        _user, tokens = await _wallet_login(service, new_wallet())

    access, refresh = claims_of(tokens["access_token"]), claims_of(tokens["refresh_token"])

    uuid.UUID(access["sid"])
    assert refresh["sid"] == access["sid"]
    assert refresh["jti"]
    assert "jti" not in access, "only refresh tokens are single use"
    assert access["token_type"] == TOKEN_TYPE_ACCESS
    assert refresh["token_type"] == TOKEN_TYPE_REFRESH
    assert await session_count(redis) == 1, "one session per login"


@pytest.mark.asyncio
async def test_each_login_is_a_session_of_its_own(
    service: AuthService, redis: fakeredis.FakeAsyncRedis, alice: User
) -> None:
    first, second = await _login(service, alice), await _login(service, alice)

    assert claims_of(first["access_token"])["sid"] != claims_of(second["access_token"])["sid"]
    assert await session_count(redis) == 2


@pytest.mark.asyncio
async def test_authenticate_returns_the_user_of_a_live_session(service: AuthService, alice: User) -> None:
    tokens = await _login(service, alice)

    assert await service.authenticate(tokens["access_token"]) is alice


# ============ What authentication refuses ============


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "token",
    [
        # Signed with this service's own key, so the token must name a live session.
        pytest.param(lambda user, tokens: create_access_token(str(user.id)), id="local-token-without-a-session"),
        pytest.param(
            lambda user, tokens: create_access_token(str(user.id), session_id=uuid.uuid7()),
            id="local-token-of-an-unknown-session",
        ),
        pytest.param(lambda user, tokens: tokens["refresh_token"], id="refresh-token-as-access-token"),
        pytest.param(lambda user, tokens: "not.a.jwt", id="garbage"),
        pytest.param(
            lambda user, tokens: create_access_token(user.username, session_id=_session_id(tokens)),
            id="subject-that-is-not-a-user-id",
        ),
        pytest.param(
            lambda user, tokens: create_access_token(
                str(user.id), expires_delta=timedelta(seconds=-1), session_id=_session_id(tokens)
            ),
            id="expired",
        ),
        pytest.param(
            lambda user, tokens: foreign_token(
                TokenSigner(generate_private_key()), user.id, TOKEN_TYPE_ACCESS, sid=str(_session_id(tokens))
            ),
            id="key-this-service-does-not-trust",
        ),
    ],
)
async def test_authenticate_refuses(service: AuthService, alice: User, token: TokenFactory) -> None:
    tokens = await _login(service, alice)

    with pytest.raises(InvalidTokenException):
        await service.authenticate(token(alice, tokens))

    # The control: the session's own access token is accepted.
    assert await service.authenticate(tokens["access_token"]) is alice


@pytest.mark.asyncio
async def test_a_session_only_vouches_for_its_own_user(
    service: AuthService, users: FakeUserRepository, alice: User
) -> None:
    bob = password_user("bob")
    users.users[bob.id] = bob
    tokens = await _login(service, alice)

    # The same session under another subject is refused.
    with pytest.raises(InvalidTokenException):
        await service.authenticate(create_access_token(str(bob.id), session_id=_session_id(tokens)))


@pytest.mark.asyncio
async def test_authenticate_refuses_a_user_who_no_longer_exists(
    service: AuthService, users: FakeUserRepository, alice: User
) -> None:
    tokens = await _login(service, alice)
    del users.users[alice.id]

    with pytest.raises(InvalidTokenException):
        await service.authenticate(tokens["access_token"])


@pytest.mark.asyncio
async def test_access_token_expires_although_its_session_lives(
    service: AuthService, alice: User, clock: time_machine.Traveller
) -> None:
    tokens = await _login(service, alice)

    clock.shift(timedelta(minutes=ACCESS_TOKEN_MINUTES, seconds=-1))
    assert await service.authenticate(tokens["access_token"]) is alice

    clock.shift(timedelta(seconds=2))
    with pytest.raises(InvalidTokenException):
        await service.authenticate(tokens["access_token"])
    # The session is still there: the refresh token gets a new access token.
    _user, refreshed = await service.refresh_tokens(tokens["refresh_token"])
    assert await service.authenticate(refreshed["access_token"]) is alice


# ============ Tokens of another trusted key ============


@pytest.mark.asyncio
async def test_token_of_a_trusted_key_is_accepted_without_a_session(
    trusted_signer: TokenSigner, service: AuthService, redis: fakeredis.FakeAsyncRedis, alice: User
) -> None:
    # The cross-backend single sign-on case: another backend issued the token, and
    # this one verifies it with nothing but that backend's public key. The session
    # it names lives in the other backend, so it cannot be checked here.
    for extra in ({}, {"sid": str(uuid.uuid7())}):
        token = foreign_token(trusted_signer, alice.id, TOKEN_TYPE_ACCESS, **extra)
        assert await service.authenticate(token) is alice

    assert await session_count(redis) == 0

    # Trusting a key means accepting its access tokens, not continuing its
    # sessions: only the issuer can exchange a refresh token.
    for extra in ({}, {"sid": str(uuid.uuid7()), "jti": str(uuid.uuid7())}):
        with pytest.raises(InvalidTokenException):
            await service.refresh_tokens(foreign_token(trusted_signer, alice.id, TOKEN_TYPE_REFRESH, **extra))


@pytest.mark.asyncio
async def test_own_tokens_are_still_checked_against_a_session_when_another_key_is_trusted(
    trusted_signer: TokenSigner, service: AuthService, alice: User
) -> None:
    tokens = await _login(service, alice)
    await service.logout(tokens["access_token"], None)

    with pytest.raises(InvalidTokenException):
        await service.authenticate(tokens["access_token"])
    with pytest.raises(InvalidTokenException):
        await service.authenticate(create_access_token(str(alice.id)))


# ============ Tokens signed before a key rotation ============


@pytest.mark.asyncio
async def test_token_of_a_previous_signing_key_lives_and_dies_with_its_session(
    previous_signer: TokenSigner, service: AuthService, alice: User
) -> None:
    # After a rotation the tokens signed with the old key are still this service's
    # own: they keep working while their session lives, and logout revokes them.
    # Were the old key merely "trusted", they would outlive the logout.
    tokens = await _login(service, alice)
    session_id = str(_session_id(tokens))
    old_access = foreign_token(previous_signer, alice.id, TOKEN_TYPE_ACCESS, sid=session_id)

    assert await service.authenticate(old_access) is alice

    await service.logout(old_access, None)

    with pytest.raises(InvalidTokenException):
        await service.authenticate(old_access)
    with pytest.raises(InvalidTokenException):
        await service.authenticate(foreign_token(previous_signer, alice.id, TOKEN_TYPE_ACCESS))


@pytest.mark.asyncio
async def test_refresh_token_of_a_previous_signing_key_continues_its_session(
    previous_signer: TokenSigner, service: AuthService, alice: User
) -> None:
    # A rotation must not log anyone out: the old refresh token is exchanged once,
    # for tokens signed with the current key.
    tokens = await _login(service, alice)
    claims = claims_of(tokens["refresh_token"])
    old_refresh = foreign_token(previous_signer, alice.id, TOKEN_TYPE_REFRESH, sid=claims["sid"], jti=claims["jti"])

    _user, refreshed = await service.refresh_tokens(old_refresh)

    assert jwt.get_unverified_header(refreshed["access_token"])["kid"] == get_token_keys().signer.key_id
    assert claims_of(refreshed["access_token"])["sid"] == claims["sid"]
    assert await service.authenticate(refreshed["access_token"]) is alice


# ============ Logout ============


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("with_access", "with_refresh"),
    [
        pytest.param(True, True, id="both-tokens"),
        pytest.param(True, False, id="access-token-only"),
        pytest.param(False, True, id="refresh-token-only"),
    ],
)
async def test_logout_invalidates_the_session(
    service: AuthService, alice: User, with_access: bool, with_refresh: bool
) -> None:
    # The reason sessions exist: a token must stop working at logout, not when it happens to expire.
    tokens = await _login(service, alice)
    other_device = await _login(service, alice)

    await service.logout(
        tokens["access_token"] if with_access else None,
        tokens["refresh_token"] if with_refresh else None,
    )

    with pytest.raises(InvalidTokenException):
        await service.authenticate(tokens["access_token"])
    with pytest.raises(InvalidTokenException):
        await service.refresh_tokens(tokens["refresh_token"])
    assert await service.authenticate(other_device["access_token"]) is alice


@pytest.mark.asyncio
async def test_logout_ignores_tokens_that_name_no_session(
    service: AuthService, redis: fakeredis.FakeAsyncRedis, alice: User
) -> None:
    tokens = await _login(service, alice)
    stranger = TokenSigner(generate_private_key())
    pairs: dict[str, tuple[str | None, str | None]] = {
        "no tokens": (None, None),
        "empty tokens": ("", ""),
        "garbage": ("not.a.jwt", "not.a.jwt"),
        "another key": (
            foreign_token(stranger, alice.id, TOKEN_TYPE_ACCESS, sid=claims_of(tokens["access_token"])["sid"]),
            foreign_token(stranger, alice.id, TOKEN_TYPE_REFRESH, sid=claims_of(tokens["access_token"])["sid"]),
        ),
        "tokens swapped": (tokens["refresh_token"], tokens["access_token"]),
        "local tokens without a session": (create_access_token(str(alice.id)), create_refresh_token(str(alice.id))),
    }

    for access_token, refresh_token in pairs.values():
        await service.logout(access_token, refresh_token)

    assert await session_count(redis) == 1, "the real session must be untouched"
    assert await service.authenticate(tokens["access_token"]) is alice


@pytest.mark.asyncio
async def test_logout_works_with_an_expired_access_token(
    service: AuthService, alice: User, clock: time_machine.Traveller
) -> None:
    tokens = await _login(service, alice)
    clock.shift(timedelta(minutes=ACCESS_TOKEN_MINUTES + 1))

    await service.logout(tokens["access_token"], tokens["refresh_token"])

    with pytest.raises(InvalidTokenException):
        await service.refresh_tokens(tokens["refresh_token"])


@pytest.mark.asyncio
async def test_revoke_sessions_ends_every_session_of_the_user(
    service: AuthService, redis: fakeredis.FakeAsyncRedis, alice: User
) -> None:
    first, second = await _login(service, alice), await _login(service, alice)
    other_user, other_tokens = await _wallet_login(service, new_wallet())

    await service.revoke_sessions(alice.id)

    for tokens in (first, second):
        with pytest.raises(InvalidTokenException):
            await service.authenticate(tokens["access_token"])
        with pytest.raises(InvalidTokenException):
            await service.refresh_tokens(tokens["refresh_token"])
    assert await service.authenticate(other_tokens["access_token"]) is other_user
    assert await session_count(redis) == 1


# ============ Refresh ============


@pytest.mark.asyncio
async def test_refresh_tokens_are_single_use(service: AuthService, alice: User, clock: time_machine.Traveller) -> None:
    # Walks a refresh token through its life: exchanged once, tolerated again for a
    # moment, then treated as stolen.
    tokens = await _login(service, alice)

    # 1. The exchange yields a new pair for the same session.
    clock.shift(timedelta(minutes=1))
    user, rotated = await service.refresh_tokens(tokens["refresh_token"])
    before, after = claims_of(tokens["refresh_token"]), claims_of(rotated["refresh_token"])

    assert user is alice
    assert after["sid"] == before["sid"], "the session continues"
    assert after["jti"] != before["jti"], "the old token would still be exchangeable"
    assert await service.authenticate(rotated["access_token"]) is alice

    # 2. A request that raced with the exchange still holds the old token. It gets
    # tokens of the rotation that already happened.
    clock.shift(REFRESH_REUSE_GRACE - timedelta(seconds=1))
    _user, raced = await service.refresh_tokens(tokens["refresh_token"])

    assert claims_of(raced["refresh_token"])["jti"] == after["jti"]
    assert claims_of(raced["refresh_token"])["sid"] == before["sid"]

    # 3. Later, the old token coming back means it was copied: the session ends for
    # everyone, including the holder of the current token.
    clock.shift(timedelta(seconds=2))
    with pytest.raises(InvalidTokenException):
        await service.refresh_tokens(tokens["refresh_token"])
    with pytest.raises(InvalidTokenException):
        await service.refresh_tokens(rotated["refresh_token"])
    with pytest.raises(InvalidTokenException):
        await service.authenticate(rotated["access_token"])


@pytest.mark.asyncio
async def test_refresh_extends_the_session(service: AuthService, alice: User, clock: time_machine.Traveller) -> None:
    # A session lives as long as it keeps being refreshed.
    tokens = await _login(service, alice)

    for _ in range(3):
        clock.shift(REFRESH_LIFETIME - timedelta(hours=1))
        _user, tokens = await service.refresh_tokens(tokens["refresh_token"])

    assert await service.authenticate(tokens["access_token"]) is alice


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "token",
    [
        pytest.param(lambda user, tokens: tokens["access_token"], id="access-token-as-refresh-token"),
        pytest.param(lambda user, tokens: "not.a.jwt", id="garbage"),
        pytest.param(
            lambda user, tokens: create_refresh_token(str(user.id), session_id=_session_id(tokens)),
            id="refresh-token-without-an-id",
        ),
        pytest.param(
            lambda user, tokens: create_refresh_token(str(user.id), token_id=claims_of(tokens["refresh_token"])["jti"]),
            id="refresh-token-without-a-session",
        ),
        pytest.param(
            lambda user, tokens: create_refresh_token(
                str(user.id), session_id=uuid.uuid7(), token_id=claims_of(tokens["refresh_token"])["jti"]
            ),
            id="session-that-does-not-exist",
        ),
        pytest.param(
            lambda user, tokens: create_refresh_token(
                user.username, session_id=_session_id(tokens), token_id=claims_of(tokens["refresh_token"])["jti"]
            ),
            id="subject-that-is-not-a-user-id",
        ),
        pytest.param(
            lambda user, tokens: create_refresh_token(
                str(user.id),
                expires_delta=timedelta(seconds=-1),
                session_id=_session_id(tokens),
                token_id=claims_of(tokens["refresh_token"])["jti"],
            ),
            id="expired",
        ),
    ],
)
async def test_refresh_is_refused(service: AuthService, alice: User, token: TokenFactory) -> None:
    tokens = await _login(service, alice)

    with pytest.raises(InvalidTokenException):
        await service.refresh_tokens(token(alice, tokens))

    # None of these presented a refresh ID the session had issued and replaced, so the session is intact.
    assert await service.authenticate(tokens["access_token"]) is alice
    await service.refresh_tokens(tokens["refresh_token"])


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["inactive", "deleted"])
async def test_refresh_is_refused_once_the_user_is_gone(
    service: AuthService, users: FakeUserRepository, alice: User, state: str
) -> None:
    tokens = await _login(service, alice)
    if state == "inactive":
        alice.is_active = False
    else:
        del users.users[alice.id]

    with pytest.raises(InvalidTokenException):
        await service.refresh_tokens(tokens["refresh_token"])


# ============ Store outage ============


@pytest.mark.asyncio
async def test_session_store_failure_is_not_a_rejection(
    service: AuthService, redis_server: fakeredis.FakeServer, alice: User
) -> None:
    # Keeps an outage from looking like bad credentials: callers answer 401 only for
    # InvalidTokenException, and a 401 makes clients drop a session that is in fact valid.
    tokens = await _login(service, alice)
    redis_server.connected = False

    with pytest.raises(RedisConnectionError):
        await service.authenticate(tokens["access_token"])
    with pytest.raises(RedisConnectionError):
        await service.refresh_tokens(tokens["refresh_token"])
    with pytest.raises(RedisConnectionError):
        await service.logout(tokens["access_token"], tokens["refresh_token"])
    with pytest.raises(RedisConnectionError):
        await service.revoke_sessions(alice.id)
    # No login without a session: tokens are never issued when the session cannot be stored.
    with pytest.raises(RedisConnectionError):
        await _login(service, alice)
    with pytest.raises(RedisConnectionError):
        await _wallet_login(service, new_wallet())


@pytest.mark.asyncio
async def test_session_store_coming_back_restores_the_session(
    service: AuthService, redis_server: fakeredis.FakeServer, alice: User
) -> None:
    # An outage must not have cost the user their session.
    tokens = await _login(service, alice)
    redis_server.connected = False
    with pytest.raises(RedisConnectionError):
        await service.authenticate(tokens["access_token"])

    redis_server.connected = True

    assert await service.authenticate(tokens["access_token"]) is alice
