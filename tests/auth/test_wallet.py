import dataclasses
from datetime import UTC, datetime, timedelta, timezone

import pytest
from eth_account import Account
from eth_account.messages import encode_defunct

from services.auth.security.wallet import (
    SignInMessage,
    checksum_address,
    generate_nonce,
    sign_in_nonce,
    verify_wallet_signature,
)

MESSAGE = "example.com wants you to sign in with your Ethereum account:\nline two"


def _sign(message: str) -> tuple[str, str]:
    """Sign a login message with a throwaway key; returns (address, bare-hex signature)."""
    account = Account.create()
    signature = Account.sign_message(encode_defunct(text=message), account.key).signature
    return account.address, signature.hex().removeprefix("0x")


# ============ Signature ============


@pytest.mark.parametrize("prefix", ["0x", ""], ids=["0x-prefixed", "bare-hex"])
def test_verify_wallet_signature_accepts_valid_signature(prefix: str) -> None:
    address, signature = _sign(MESSAGE)

    assert verify_wallet_signature(address, MESSAGE, prefix + signature) is True


def test_verify_wallet_signature_ignores_address_case() -> None:
    address, signature = _sign(MESSAGE)

    assert verify_wallet_signature(address.lower(), MESSAGE, "0x" + signature) is True


def test_verify_wallet_signature_rejects_other_wallet() -> None:
    _address, signature = _sign(MESSAGE)

    assert verify_wallet_signature(Account.create().address, MESSAGE, "0x" + signature) is False


def test_verify_wallet_signature_rejects_tampered_message() -> None:
    address, signature = _sign(MESSAGE)

    assert verify_wallet_signature(address, MESSAGE + "!", "0x" + signature) is False


@pytest.mark.parametrize("signature", ["", "0x", "0xdeadbeef", "not-hex"])
def test_verify_wallet_signature_rejects_malformed_signature(signature: str) -> None:
    address, _signature = _sign(MESSAGE)

    assert verify_wallet_signature(address, MESSAGE, signature) is False


# ============ Address ============


@pytest.mark.parametrize(
    "expected",
    [
        # Test vectors from EIP-55.
        "0x52908400098527886E0F7030069857D2E4169EE7",
        "0xde709f2102306220921060314715629080e2fb77",
        "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed",
        "0xfB6916095ca1df60bB79Ce92cE3Ea74c37c5d359",
    ],
)
def test_checksum_address_renders_any_spelling_in_checksum_form(expected: str) -> None:
    for spelling in (expected, expected.lower(), "0x" + expected[2:].upper(), "0X" + expected[2:], expected[2:]):
        assert checksum_address(spelling) == expected


@pytest.mark.parametrize(
    "address",
    ["", "0x1234", "0x" + "z" * 40, "z" * 42, "52908400098527886E0F7030069857D2E4169EE7xx", "0x" + "1" * 41],
)
def test_checksum_address_rejects_a_malformed_address(address: str) -> None:
    with pytest.raises(ValueError, match="Not a valid EVM address"):
        checksum_address(address)


# ============ Sign-in message (EIP-4361) ============

SIGN_IN_MESSAGE = SignInMessage(
    domain="app.example.com",
    address="0x52908400098527886E0F7030069857D2E4169EE7",
    statement="Sign in to Dexter.",
    uri="https://app.example.com",
    chain_id=56,
    nonce="0f3a9c5d7e1b2a4c",
    issued_at=datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
    expires_at=datetime(2026, 1, 2, 3, 9, 5, tzinfo=UTC),
)


def test_sign_in_message_layout() -> None:
    # Pins the EIP-4361 layout byte for byte: wallets parse it, and the signature
    # covers every character. The Go backends pin the same text.
    assert SIGN_IN_MESSAGE.render() == (
        "app.example.com wants you to sign in with your Ethereum account:\n"
        "0x52908400098527886E0F7030069857D2E4169EE7\n"
        "\n"
        "Sign in to Dexter.\n"
        "\n"
        "URI: https://app.example.com\n"
        "Version: 1\n"
        "Chain ID: 56\n"
        "Nonce: 0f3a9c5d7e1b2a4c\n"
        "Issued At: 2026-01-02T03:04:05Z\n"
        "Expiration Time: 2026-01-02T03:09:05Z"
    )


def test_sign_in_message_layout_without_statement() -> None:
    message = dataclasses.replace(SIGN_IN_MESSAGE, statement="")

    # EIP-4361 keeps both blank lines when the statement is left out.
    assert message.render() == (
        "app.example.com wants you to sign in with your Ethereum account:\n"
        "0x52908400098527886E0F7030069857D2E4169EE7\n"
        "\n"
        "\n"
        "URI: https://app.example.com\n"
        "Version: 1\n"
        "Chain ID: 56\n"
        "Nonce: 0f3a9c5d7e1b2a4c\n"
        "Issued At: 2026-01-02T03:04:05Z\n"
        "Expiration Time: 2026-01-02T03:09:05Z"
    )


def test_sign_in_message_renders_timestamps_in_utc_with_second_precision() -> None:
    utc_plus_8 = timezone(timedelta(hours=8))
    message = dataclasses.replace(
        SIGN_IN_MESSAGE,
        # The same instants, in another zone and with a fraction of a second.
        issued_at=SIGN_IN_MESSAGE.issued_at.astimezone(utc_plus_8).replace(microsecond=999_999),
        expires_at=SIGN_IN_MESSAGE.expires_at.astimezone(utc_plus_8),
    )

    assert message.render() == SIGN_IN_MESSAGE.render()


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        pytest.param(SIGN_IN_MESSAGE.render(), "0f3a9c5d7e1b2a4c", id="rendered-message"),
        pytest.param("Sign this message to login: abc", None, id="legacy-free-form-message"),
        pytest.param("Nonce: \nIssued At: now", None, id="empty-nonce"),
        pytest.param("URI: x Nonce: abc", None, id="nonce-not-at-the-start-of-a-line"),
        pytest.param("", None, id="empty"),
    ],
)
def test_sign_in_nonce(message: str, expected: str | None) -> None:
    assert sign_in_nonce(message) == expected


def test_generate_nonce_is_unpredictable_and_long_enough_for_eip_4361() -> None:
    first, second = generate_nonce(), generate_nonce()

    assert first != second
    assert len(first) == 64
    assert first.isalnum()
