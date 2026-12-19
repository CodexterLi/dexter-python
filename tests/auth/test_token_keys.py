import base64
import stat
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.core.security.token_keys import (
    generate_private_key,
    key_id,
    load_or_create_private_key,
    parse_private_key,
    parse_public_key,
    private_key_one_line,
    private_key_pem,
    public_key_pem,
    public_key_x,
)


def _raw(key: Ed25519PublicKey) -> bytes:
    return key.public_bytes(encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw)


def test_key_id_is_the_rfc_7638_thumbprint() -> None:
    # The Ed25519 key and its thumbprint from RFC 8037, appendix A.3.
    x = "11qYAYKxCrfVS_7TyWQHOg7hcvPapiMlrwIaaPcHURo"
    key = Ed25519PublicKey.from_public_bytes(base64.urlsafe_b64decode(x + "="))

    assert public_key_x(key) == x
    assert key_id(key) == "kPrK_qmxVWaYVA9wwBF6Iuo3vVzz7TxHCTwXBygrS4k"


def test_private_key_round_trips_through_both_forms() -> None:
    key = generate_private_key()
    expected = _raw(key.public_key())

    from_pem = parse_private_key(private_key_pem(key))
    from_one_line = parse_private_key(private_key_one_line(key))

    assert _raw(from_pem.public_key()) == expected
    assert _raw(from_one_line.public_key()) == expected
    assert "\n" not in private_key_one_line(key)


def test_public_key_round_trips_through_both_forms() -> None:
    key = generate_private_key().public_key()
    pem = public_key_pem(key)
    one_line = "".join(pem.strip().splitlines()[1:-1])

    assert _raw(parse_public_key(pem)) == _raw(key)
    assert _raw(parse_public_key(one_line)) == _raw(key)
    assert _raw(parse_public_key(f"  {one_line}\n")) == _raw(key)


def _rsa_private_pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        pytest.param("", "key is empty", id="empty"),
        pytest.param("   \n", "key is empty", id="blank"),
        pytest.param("change-me", "neither PEM nor base64", id="placeholder"),
        pytest.param(
            base64.b64encode(b"not a key").decode(), "not a PKCS#8 private key", id="base64-of-something-else"
        ),
        pytest.param("-----BEGIN PRIVATE KEY-----\nAAAA", "malformed PEM", id="truncated-pem"),
        pytest.param("-----BEGIN PRIVATE KEY-----\n!!!\n-----END PRIVATE KEY-----", "malformed PEM", id="bad-pem-body"),
    ],
)
def test_parse_private_key_rejects(text: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        parse_private_key(text)


def test_parse_private_key_rejects_a_public_key() -> None:
    public_pem = public_key_pem(generate_private_key().public_key())

    with pytest.raises(ValueError, match="PEM block is 'PUBLIC KEY', want 'PRIVATE KEY'"):
        parse_private_key(public_pem)


def test_parse_private_key_rejects_another_algorithm() -> None:
    with pytest.raises(ValueError, match="not an Ed25519 key"):
        parse_private_key(_rsa_private_pem())


def test_parse_public_key_rejects_a_private_key() -> None:
    key = generate_private_key()

    with pytest.raises(ValueError, match="PEM block is 'PRIVATE KEY', want 'PUBLIC KEY'"):
        parse_public_key(private_key_pem(key))
    with pytest.raises(ValueError, match="not a SubjectPublicKeyInfo public key"):
        parse_public_key(private_key_one_line(key))


def test_load_or_create_private_key_creates_once_and_reuses(tmp_path: Path) -> None:
    path = tmp_path / "jwt.dev.pem"

    first, created = load_or_create_private_key(path)
    second, created_again = load_or_create_private_key(path)

    assert created is True
    assert created_again is False
    assert _raw(first.public_key()) == _raw(second.public_key())
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert path.read_text(encoding="ascii").startswith("-----BEGIN PRIVATE KEY-----")


def test_load_or_create_private_key_does_not_replace_a_bad_file(tmp_path: Path) -> None:
    path = tmp_path / "jwt.dev.pem"
    path.write_text("change-me", encoding="ascii")

    with pytest.raises(ValueError, match=r"jwt\.dev\.pem"):
        load_or_create_private_key(path)

    assert path.read_text(encoding="ascii") == "change-me"
