"""Wallet login with a Sign-In with Ethereum message: issued by the server, single use, signed by the wallet."""

from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import fakeredis
import pytest
import time_machine
import yaml
from pydantic import ValidationError

from app.core.errors import ErrorReason
from services.auth.config import Settings
from services.auth.redis_keys import AuthKeys
from services.auth.security.wallet import sign_in_nonce
from services.auth.services import AuthService
from services.auth.services.exceptions import (
    InvalidCredentialsException,
    InvalidWalletAddressException,
    SignatureMismatchException,
    SignInMessageExpiredException,
    SignInMessageMismatchException,
)

from .helpers import NONCE_TTL_SECONDS, FakeUserRepository, claims_of, new_wallet, session_count, sign_message

NONCE_TTL = timedelta(seconds=NONCE_TTL_SECONDS)

WALLET = new_wallet()
STRANGER = new_wallet()

# What a refused attempt submits, given the issued message: (address, signature, message).
Attempt = Callable[[str], tuple[str, str, str]]


async def _issued(service: AuthService, address: str = WALLET.address) -> str:
    """Ask the service for the sign-in message of a wallet."""
    _nonce, message = await service.get_wallet_nonce(address)
    return message


# ============ The message ============


@pytest.mark.asyncio
async def test_nonce_endpoint_issues_a_sign_in_message(service: AuthService, clock: time_machine.Traveller) -> None:
    nonce, message = await service.get_wallet_nonce(WALLET.address)

    # The clock starts at 2026-01-02T03:04:05Z and the nonce lives 5 minutes.
    assert message == (
        "app.example.com wants you to sign in with your Ethereum account:\n"
        f"{WALLET.address}\n"
        "\n"
        "Sign in to the test app.\n"
        "\n"
        "URI: https://app.example.com\n"
        "Version: 1\n"
        "Chain ID: 56\n"
        f"Nonce: {nonce}\n"
        "Issued At: 2026-01-02T03:04:05Z\n"
        "Expiration Time: 2026-01-02T03:09:05Z"
    )
    assert sign_in_nonce(message) == nonce


@pytest.mark.asyncio
async def test_message_names_the_address_in_checksum_form_whatever_case_the_client_sent(
    service: AuthService,
) -> None:
    for spelling in (WALLET.address.lower(), "0x" + WALLET.address[2:].upper(), WALLET.address):
        assert f"\n{WALLET.address}\n" in await _issued(service, spelling)


@pytest.mark.asyncio
async def test_every_request_gets_its_own_nonce(service: AuthService) -> None:
    first, _message = await service.get_wallet_nonce(WALLET.address)
    second, _message = await service.get_wallet_nonce(WALLET.address)

    assert first != second


@pytest.mark.asyncio
async def test_issued_message_is_stored_under_its_nonce_until_it_expires(
    service: AuthService, redis: fakeredis.FakeAsyncRedis
) -> None:
    nonce, message = await service.get_wallet_nonce(WALLET.address)
    key = AuthKeys.challenge("wallet", nonce)

    assert await redis.get(key) == message.encode()
    assert await redis.pttl(key) == NONCE_TTL_SECONDS * 1000


@pytest.mark.asyncio
@pytest.mark.parametrize("address", ["", "0x1234", "z" * 42, "52908400098527886E0F7030069857D2E4169EE7xx"])
async def test_malformed_address_is_a_bad_request(service: AuthService, address: str) -> None:
    with pytest.raises(InvalidWalletAddressException) as nonce_error:
        await service.get_wallet_nonce(address)
    with pytest.raises(InvalidWalletAddressException) as login_error:
        await service.wallet_login(address, "0x00", "Nonce: abc")

    assert nonce_error.value.status_code == login_error.value.status_code == 400
    assert nonce_error.value.reason == login_error.value.reason == ErrorReason.INVALID_REQUEST


# ============ Logging in ============


@pytest.mark.asyncio
async def test_wallet_login_registers_a_new_wallet_and_starts_a_session(
    service: AuthService, users: FakeUserRepository, redis: fakeredis.FakeAsyncRedis
) -> None:
    message = await _issued(service)

    user, tokens = await service.wallet_login(WALLET.address, sign_message(WALLET, message), message)

    assert user.wallet_address == WALLET.address.lower()
    assert list(users.users) == [user.id]
    assert claims_of(tokens["access_token"])["sub"] == str(user.id)
    assert await service.authenticate(tokens["access_token"]) is user
    assert await session_count(redis) == 1


@pytest.mark.asyncio
async def test_address_case_does_not_matter(service: AuthService) -> None:
    # The address may arrive in any case; it names the same wallet and the same user.
    message = await _issued(service)
    first, _tokens = await service.wallet_login(WALLET.address, sign_message(WALLET, message), message)

    # The message is requested with one spelling of the address and answered with another.
    message = await _issued(service, WALLET.address[2:].upper())
    again, _tokens = await service.wallet_login(WALLET.address.lower(), sign_message(WALLET, message), message)

    assert again is first


@pytest.mark.asyncio
async def test_inactive_wallet_user_cannot_log_in(
    service: AuthService, users: FakeUserRepository, redis: fakeredis.FakeAsyncRedis
) -> None:
    message = await _issued(service)
    user, _tokens = await service.wallet_login(WALLET.address, sign_message(WALLET, message), message)
    await service.revoke_sessions(user.id)
    user.is_active = False

    message = await _issued(service)
    with pytest.raises(ValueError, match="inactive"):
        await service.wallet_login(WALLET.address, sign_message(WALLET, message), message)

    assert await session_count(redis) == 0


@pytest.mark.asyncio
async def test_message_and_signature_of_the_shared_contract_log_in(
    service: AuthService, redis: fakeredis.FakeAsyncRedis
) -> None:
    # The contract shared by the backends holds one issued message and a real wallet
    # signature of it. Had this backend issued that message, the signature must log in.
    contract = yaml.safe_load((Path(__file__).parents[2] / "docs/api/contract.yaml").read_text(encoding="utf-8"))
    vector = contract["x-contract"]["wallet-login"]["test-vector"]
    await redis.set(AuthKeys.challenge("wallet", vector["nonce"]), vector["message"])

    user, _tokens = await service.wallet_login(vector["address"].lower(), vector["signature"], vector["message"])

    assert user.wallet_address == vector["address"].lower()


# ============ What is refused ============


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("attempt", "expected"),
    [
        pytest.param(
            lambda message: (WALLET.address, sign_message(STRANGER, message), message),
            SignatureMismatchException,
            id="signed-by-another-wallet",
        ),
        pytest.param(
            lambda message: (WALLET.address, "0xsignature", message),
            SignatureMismatchException,
            id="placeholder-signature",
        ),
        pytest.param(
            lambda message: (WALLET.address, sign_message(WALLET, "something else"), message),
            SignatureMismatchException,
            id="signature-of-another-message",
        ),
        pytest.param(
            lambda message: (
                WALLET.address,
                sign_message(WALLET, message.replace("app.example.com", "evil.example.net", 1)),
                message.replace("app.example.com", "evil.example.net", 1),
            ),
            SignInMessageMismatchException,
            id="message-altered-after-it-was-issued",
        ),
        pytest.param(
            lambda message: (
                WALLET.address,
                sign_message(WALLET, "Sign this message to login\nNonce: " + sign_in_nonce(message)),
                "Sign this message to login\nNonce: " + sign_in_nonce(message),
            ),
            SignInMessageMismatchException,
            id="message-the-client-made-up-around-a-real-nonce",
        ),
        pytest.param(
            lambda message: (STRANGER.address, sign_message(STRANGER, message), message),
            SignInMessageMismatchException,
            id="message-issued-to-another-wallet",
        ),
        pytest.param(
            lambda message: (WALLET.address, sign_message(WALLET, "hello"), "hello"),
            SignInMessageMismatchException,
            id="message-without-a-nonce",
        ),
        pytest.param(
            # What this backend accepted before it issued the message itself.
            lambda message: (
                WALLET.address,
                sign_message(WALLET, "Sign this message to login: " + sign_in_nonce(message)),
                "Sign this message to login: " + sign_in_nonce(message),
            ),
            SignInMessageMismatchException,
            id="legacy-free-form-message",
        ),
        pytest.param(
            lambda message: (
                WALLET.address,
                sign_message(WALLET, message.replace(sign_in_nonce(message), "f" * 64)),
                message.replace(sign_in_nonce(message), "f" * 64),
            ),
            SignInMessageExpiredException,
            id="nonce-that-was-never-issued",
        ),
        pytest.param(
            # A lone surrogate, as a JSON "\\ud800" escape decodes to: it cannot be stored or compared as text.
            lambda message: (WALLET.address, "0xsignature", message + "\ud800"),
            SignInMessageMismatchException,
            id="message-that-is-not-valid-text",
        ),
    ],
)
async def test_wallet_login_is_refused(
    service: AuthService,
    users: FakeUserRepository,
    redis: fakeredis.FakeAsyncRedis,
    attempt: Attempt,
    expected: type[InvalidCredentialsException],
) -> None:
    # Regression test: the login used to accept any message the client made up, so a
    # signature captured anywhere could be replayed.
    message = await _issued(service)
    address, signature, sent = attempt(message)

    with pytest.raises(InvalidCredentialsException) as refusal:
        await service.wallet_login(address, signature, sent)

    assert type(refusal.value) is expected
    assert (refusal.value.status_code, refusal.value.reason) == (401, ErrorReason.INVALID_CREDENTIALS)
    assert refusal.value.message == expected().message
    assert await session_count(redis) == 0, "a refused login left a session behind"
    assert users.users == {}, "a refused login registered the wallet"


def test_each_refusal_says_which_check_failed() -> None:
    # One reason for every refused login; the message tells a developer which check failed.
    refusals = [SignInMessageExpiredException(), SignInMessageMismatchException(), SignatureMismatchException()]

    assert {refusal.message for refusal in refusals} == {
        "Sign-in message expired or already used; request a new one",
        "Sign-in message is not the one issued to this wallet",
        "Signature does not match the wallet",
    }
    assert {refusal.reason for refusal in refusals} == {ErrorReason.INVALID_CREDENTIALS}


# ============ A nonce is good for one attempt ============


@pytest.mark.asyncio
async def test_nonce_is_single_use_after_a_successful_login(service: AuthService) -> None:
    # A captured request cannot be replayed.
    message = await _issued(service)
    signature = sign_message(WALLET, message)
    await service.wallet_login(WALLET.address, signature, message)

    with pytest.raises(SignInMessageExpiredException):
        await service.wallet_login(WALLET.address, signature, message)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failed_attempt",
    [
        pytest.param(lambda message: (WALLET.address, "0xsignature", message), id="bad-signature"),
        pytest.param(
            lambda message: (STRANGER.address, sign_message(STRANGER, message), message),
            id="another-wallet",
        ),
        pytest.param(
            lambda message: (WALLET.address, "0xsignature", message + " "),
            id="altered-message",
        ),
    ],
)
async def test_nonce_is_single_use_after_a_failed_attempt(
    service: AuthService, redis: fakeredis.FakeAsyncRedis, failed_attempt: Attempt
) -> None:
    # A failed attempt cannot be retried against the same nonce.
    message = await _issued(service)
    with pytest.raises(InvalidCredentialsException):
        await service.wallet_login(*failed_attempt(message))

    assert not await redis.exists(AuthKeys.challenge("wallet", sign_in_nonce(message)))
    # Even the right signature is too late now.
    with pytest.raises(SignInMessageExpiredException):
        await service.wallet_login(WALLET.address, sign_message(WALLET, message), message)


@pytest.mark.asyncio
async def test_nonce_expires(service: AuthService, clock: time_machine.Traveller) -> None:
    message = await _issued(service)
    clock.shift(NONCE_TTL - timedelta(seconds=1))
    await service.wallet_login(WALLET.address, sign_message(WALLET, message), message)

    message = await _issued(service)
    clock.shift(NONCE_TTL + timedelta(seconds=1))
    with pytest.raises(SignInMessageExpiredException):
        await service.wallet_login(WALLET.address, sign_message(WALLET, message), message)


# ============ Settings ============


def _settings(**overrides: Any) -> Settings:
    """Settings built from explicit values only, whatever the local .env or environment holds."""
    values: dict[str, Any] = {
        "SIWE_DOMAIN": "app.example.com",
        "SIWE_URI": "https://app.example.com",
        "SIWE_STATEMENT": "Sign in to the test app.",
        "SIWE_CHAIN_ID": 56,
        "SIWE_NONCE_TTL_SECONDS": 300,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def test_complete_sign_in_settings_load() -> None:
    config = _settings()

    assert (config.SIWE_DOMAIN, config.SIWE_CHAIN_ID) == ("app.example.com", 56)
    # A statement is optional.
    assert _settings(SIWE_STATEMENT="").SIWE_STATEMENT == ""


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("SIWE_DOMAIN", ""),
        ("SIWE_URI", ""),
        ("SIWE_STATEMENT", "line one\nline two"),
        ("SIWE_STATEMENT", "line one\rline two"),
        ("SIWE_CHAIN_ID", 0),
        ("SIWE_NONCE_TTL_SECONDS", 0),
    ],
)
def test_sign_in_settings_that_would_render_a_malformed_message_stop_the_startup(name: str, value: Any) -> None:
    with pytest.raises(ValidationError, match=name):
        _settings(**{name: value})


def test_sign_in_setting_defaults_match_the_go_backend() -> None:
    defaults = {name: field.default for name, field in Settings.model_fields.items() if name.startswith("SIWE_")}

    assert defaults == {
        "SIWE_DOMAIN": "localhost:5173",
        "SIWE_URI": "http://localhost:5173",
        "SIWE_STATEMENT": "Sign in to Dexter.",
        "SIWE_CHAIN_ID": 1,
        "SIWE_NONCE_TTL_SECONDS": 300,
    }
