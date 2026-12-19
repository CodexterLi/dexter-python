import base64
import hashlib
import hmac
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple
from uuid import UUID, uuid7

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.config.settings import Settings, settings
from app.core.security.jwt import (
    ALGORITHM,
    DEV_SIGNING_KEY_FILE,
    TOKEN_TYPE_ACCESS,
    TOKEN_TYPE_REFRESH,
    TokenClaims,
    TokenVerifier,
    load_verification_keys,
    verify_claims,
)
from app.core.security.token_keys import (
    generate_private_key,
    key_id,
    private_key_one_line,
    private_key_pem,
    public_key_pem,
)
from services.auth.config import Settings as AuthSettings
from services.auth.security.tokens import (
    TokenSigner,
    create_access_token,
    create_refresh_token,
    decode_token,
    get_token_keys,
    load_signing_key,
    load_token_keys,
    verify_token,
)

ISSUER = "dexter-test"
USER_ID = "0190a6f0-0000-7000-8000-000000000001"

KEY = generate_private_key()
OTHER_KEY = generate_private_key()
SIGNER = TokenSigner(KEY)
VERIFIER = TokenVerifier(ISSUER, [SIGNER.public_key])


def _now() -> int:
    return int(datetime.now(UTC).timestamp())


def _claims(**overrides: Any) -> dict[str, Any]:
    """Valid claims; an override of None drops the claim."""
    claims: dict[str, Any] = {
        "iss": ISSUER,
        "sub": USER_ID,
        "iat": _now(),
        "exp": _now() + 300,
        "token_type": TOKEN_TYPE_ACCESS,
    }
    claims.update(overrides)
    return {name: value for name, value in claims.items() if value is not None}


def _segment(value: dict[str, Any] | bytes) -> str:
    data = value if isinstance(value, bytes) else json.dumps(value, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _forge(header: dict[str, Any], claims: dict[str, Any], sign: Callable[[bytes], bytes]) -> str:
    """Assemble a token by hand, past the guard rails of the JWT library."""
    signing_input = f"{_segment(header)}.{_segment(claims)}"
    return f"{signing_input}.{_segment(sign(signing_input.encode()))}"


# ============ Issuing with the configured key ============


def test_access_token_carries_exactly_the_shared_claims() -> None:
    token = create_access_token(USER_ID, expires_delta=timedelta(minutes=5))

    payload = decode_token(token, expected_type=TOKEN_TYPE_ACCESS)

    assert set(payload) == {"iss", "sub", "iat", "exp", "token_type"}
    assert payload["iss"] == settings.JWT_ISSUER
    assert payload["sub"] == USER_ID
    assert payload["token_type"] == TOKEN_TYPE_ACCESS
    assert abs(payload["iat"] - _now()) <= 5
    assert 0 < payload["exp"] - _now() <= 300


def test_token_header_names_the_algorithm_and_the_key() -> None:
    header = jwt.get_unverified_header(create_access_token(USER_ID))

    assert header["alg"] == ALGORITHM == "EdDSA"
    assert header["kid"] == get_token_keys().signer.key_id


def test_refresh_token_sets_refresh_type() -> None:
    token = create_refresh_token(USER_ID, expires_delta=timedelta(days=1))

    payload = decode_token(token, expected_type=TOKEN_TYPE_REFRESH)

    assert payload["sub"] == USER_ID
    assert payload["token_type"] == TOKEN_TYPE_REFRESH
    assert 0 < payload["exp"] - _now() <= 86400


def test_decode_token_rejects_refresh_token_when_access_expected() -> None:
    token = create_refresh_token(USER_ID)

    with pytest.raises(jwt.InvalidTokenError):
        decode_token(token, expected_type=TOKEN_TYPE_ACCESS)


def test_decode_token_rejects_access_token_when_refresh_expected() -> None:
    token = create_access_token(USER_ID)

    with pytest.raises(jwt.InvalidTokenError):
        decode_token(token, expected_type=TOKEN_TYPE_REFRESH)


def test_decode_token_rejects_expired_token() -> None:
    token = create_access_token(USER_ID, expires_delta=timedelta(seconds=-1))

    with pytest.raises(jwt.ExpiredSignatureError):
        decode_token(token, expected_type=TOKEN_TYPE_ACCESS)


# ============ Tokens and their session ============


def test_tokens_name_their_session_and_only_refresh_tokens_carry_an_id() -> None:
    session_id = uuid7()

    access = decode_token(create_access_token(USER_ID, session_id=session_id))
    refresh = decode_token(create_refresh_token(USER_ID, session_id=session_id, token_id="refresh-1"))

    assert set(access) == {"iss", "sub", "iat", "exp", "token_type", "sid"}
    assert set(refresh) == {"iss", "sub", "iat", "exp", "token_type", "sid", "jti"}
    assert access["sid"] == refresh["sid"] == str(session_id)
    assert refresh["jti"] == "refresh-1"


def test_verify_token_returns_who_the_token_is_for_and_its_session() -> None:
    session_id = uuid7()

    access = verify_token(create_access_token(USER_ID, session_id=session_id), expected_type=TOKEN_TYPE_ACCESS)
    refresh = verify_token(
        create_refresh_token(USER_ID, session_id=session_id, token_id="refresh-1"), expected_type=TOKEN_TYPE_REFRESH
    )

    assert access == TokenClaims(
        user_id=UUID(USER_ID), token_type=TOKEN_TYPE_ACCESS, session_id=session_id, token_id=None, local=True
    )
    assert refresh == TokenClaims(
        user_id=UUID(USER_ID), token_type=TOKEN_TYPE_REFRESH, session_id=session_id, token_id="refresh-1", local=True
    )


def test_verify_token_rejects_a_subject_that_is_not_a_user_id() -> None:
    # Tokens issued before the subject became the user ID carried a username.
    token = create_access_token("alice", session_id=uuid7())

    with pytest.raises(jwt.InvalidTokenError, match="not a user ID"):
        verify_token(token, expected_type=TOKEN_TYPE_ACCESS)


def test_verify_token_rejects_the_other_token_type() -> None:
    session_id = uuid7()

    with pytest.raises(jwt.InvalidTokenError, match="type mismatch"):
        verify_token(create_refresh_token(USER_ID, session_id=session_id), expected_type=TOKEN_TYPE_ACCESS)
    with pytest.raises(jwt.InvalidTokenError, match="type mismatch"):
        verify_token(create_access_token(USER_ID, session_id=session_id), expected_type=TOKEN_TYPE_REFRESH)


@pytest.mark.parametrize("session", [None, "not-a-uuid", 7], ids=["absent", "not-a-uuid", "not-a-string"])
def test_verify_token_requires_a_session_of_tokens_signed_with_the_own_key(session: Any) -> None:
    # A token this process signed always names its session: without one it could never be revoked.
    token = get_token_keys().signer.sign(_claims(iss=settings.JWT_ISSUER, sid=session))

    with pytest.raises(jwt.InvalidTokenError, match="names no session"):
        verify_token(token, expected_type=TOKEN_TYPE_ACCESS)


@pytest.mark.parametrize("session", [None, "not-a-uuid"], ids=["absent", "not-a-uuid"])
def test_verify_token_accepts_a_token_of_another_trusted_key_without_a_session(
    trusted_signer: TokenSigner, session: str | None
) -> None:
    # Another issuer's session means nothing here, so its token stands on its signature alone.
    token = trusted_signer.sign(_claims(iss=settings.JWT_ISSUER, sid=session))

    claims = verify_token(token, expected_type=TOKEN_TYPE_ACCESS)
    own = verify_token(create_access_token(USER_ID, session_id=uuid7()), expected_type=TOKEN_TYPE_ACCESS)

    assert claims.user_id == UUID(USER_ID)
    assert claims.local is False
    assert claims.session_id is None
    assert own.local is True


@pytest.mark.parametrize("session", [None, "not-a-uuid"], ids=["absent", "not-a-uuid"])
def test_verify_token_requires_a_session_of_tokens_signed_with_a_previous_key(
    previous_signer: TokenSigner, session: str | None
) -> None:
    # A key this service signed with before a rotation still signs its own tokens: they
    # must stay revocable, unlike the tokens of another issuer.
    with pytest.raises(jwt.InvalidTokenError, match="names no session"):
        verify_token(
            previous_signer.sign(_claims(iss=settings.JWT_ISSUER, sid=session)), expected_type=TOKEN_TYPE_ACCESS
        )


def test_verify_token_treats_a_previous_key_as_its_own(previous_signer: TokenSigner) -> None:
    session_id = uuid7()
    token = previous_signer.sign(_claims(iss=settings.JWT_ISSUER, sid=str(session_id)))

    claims = verify_token(token, expected_type=TOKEN_TYPE_ACCESS)

    assert claims.local is True
    assert claims.session_id == session_id


def test_verify_key_reports_which_key_signed_the_token() -> None:
    other = TokenSigner(OTHER_KEY)
    verifier = TokenVerifier(ISSUER, [SIGNER.public_key, other.public_key])

    assert verifier.verify_key(SIGNER.sign(_claims()))[0] == SIGNER.key_id
    assert verifier.verify_key(other.sign(_claims()))[0] == other.key_id
    assert verifier.verify_key(other.sign(_claims()))[1]["sub"] == USER_ID


# ============ Verifying ============


def test_verifier_accepts_a_token_of_its_issuer_and_key() -> None:
    payload = VERIFIER.verify(SIGNER.sign(_claims()))

    assert payload["sub"] == USER_ID


def _tampered() -> str:
    header, _payload, signature = SIGNER.sign(_claims()).split(".")
    return f"{header}.{_segment(_claims(sub='0190a6f0-0000-7000-8000-00000000beef'))}.{signature}"


def _public_bytes() -> bytes:
    return SIGNER.public_key.public_bytes(encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw)


@pytest.mark.parametrize(
    "token",
    [
        pytest.param(lambda: SIGNER.sign(_claims(exp=_now() - 1)), id="expired"),
        pytest.param(lambda: SIGNER.sign(_claims(exp=None)), id="no-expiry"),
        pytest.param(lambda: SIGNER.sign(_claims(iat=_now() + 3600)), id="issued-in-the-future"),
        pytest.param(lambda: SIGNER.sign(_claims(iss="someone-else")), id="other-issuer"),
        pytest.param(lambda: SIGNER.sign(_claims(iss=None)), id="no-issuer"),
        pytest.param(lambda: SIGNER.sign(_claims(sub=None)), id="no-subject"),
        pytest.param(lambda: SIGNER.sign(_claims(token_type=None)), id="no-token-type"),
        pytest.param(lambda: TokenSigner(OTHER_KEY).sign(_claims()), id="unknown-key"),
        pytest.param(
            lambda: jwt.encode(_claims(), OTHER_KEY, algorithm=ALGORITHM, headers={"kid": SIGNER.key_id}),
            id="unknown-key-under-a-trusted-kid",
        ),
        pytest.param(lambda: jwt.encode(_claims(), KEY, algorithm=ALGORITHM), id="no-kid"),
        pytest.param(
            # Algorithm confusion: an HMAC keyed with the (public) verification key.
            lambda: _forge(
                {"alg": "HS256", "typ": "JWT", "kid": SIGNER.key_id},
                _claims(),
                lambda data: hmac.new(_public_bytes(), data, hashlib.sha256).digest(),
            ),
            id="hs256-keyed-with-the-public-key",
        ),
        pytest.param(
            lambda: _forge({"alg": "none", "typ": "JWT", "kid": SIGNER.key_id}, _claims(), lambda data: b""),
            id="alg-none",
        ),
        pytest.param(_tampered, id="tampered-payload"),
        pytest.param(lambda: SIGNER.sign(_claims())[:-8], id="truncated-signature"),
        pytest.param(lambda: "not-a-token", id="garbage"),
        pytest.param(lambda: "", id="empty"),
    ],
)
def test_verifier_rejects(token: Callable[[], str]) -> None:
    with pytest.raises(jwt.InvalidTokenError):
        VERIFIER.verify(token())


def test_verifier_accepts_every_trusted_key() -> None:
    # During a rotation the verifier trusts the new key and the previous one.
    old, new = TokenSigner(OTHER_KEY), SIGNER
    verifier = TokenVerifier(ISSUER, [new.public_key, old.public_key])

    assert verifier.verify(new.sign(_claims()))["sub"] == USER_ID
    assert verifier.verify(old.sign(_claims()))["sub"] == USER_ID


def test_jwks_lists_the_trusted_public_keys_by_key_id() -> None:
    other = TokenSigner(OTHER_KEY)
    verifier = TokenVerifier(ISSUER, [SIGNER.public_key, other.public_key])

    keys = verifier.jwks()["keys"]

    assert [key["kid"] for key in keys] == sorted([SIGNER.key_id, other.key_id])
    for key in keys:
        assert set(key) == {"kty", "crv", "x", "kid", "use", "alg"}
        assert (key["kty"], key["crv"], key["use"], key["alg"]) == ("OKP", "Ed25519", "sig", "EdDSA")
        raw = base64.urlsafe_b64decode(key["x"] + "=")
        assert len(raw) == 32


def test_verifier_needs_an_issuer_and_a_key() -> None:
    with pytest.raises(ValueError, match="issuer is required"):
        TokenVerifier("", [SIGNER.public_key])
    with pytest.raises(ValueError, match="at least one public key"):
        TokenVerifier(ISSUER, [])


# ============ Loading the keys from the configuration ============


class Config(NamedTuple):
    """The auth service's settings and the kernel's, as one deployment configures them."""

    auth: AuthSettings
    kernel: Settings


def _settings(**overrides: Any) -> Config:
    """Settings built from explicit values only, whatever the local .env or environment holds."""
    values: dict[str, Any] = {
        "ENVIRONMENT": "development",
        "JWT_ISSUER": ISSUER,
        "JWT_PRIVATE_KEY": None,
        "JWT_PRIVATE_KEY_FILE": None,
        "JWT_PUBLIC_KEYS": [],
        "JWT_TRUSTED_PUBLIC_KEYS": [],
    }
    values.update(overrides)
    auth = {name: value for name, value in values.items() if name in AuthSettings.model_fields}
    kernel = {name: value for name, value in values.items() if name in Settings.model_fields}
    assert auth.keys() | kernel.keys() == values.keys(), "every value belongs to one of the two"
    return Config(AuthSettings(_env_file=None, **auth), Settings(_env_file=None, **kernel))


def _signing_key(config: Config) -> Ed25519PrivateKey:
    return load_signing_key(config.auth, environment=config.kernel.ENVIRONMENT)


def _key_id_of(config: Config) -> str:
    return key_id(_signing_key(config).public_key())


@pytest.mark.parametrize("form", [private_key_pem, private_key_one_line], ids=["pem", "one-line"])
@pytest.mark.parametrize("environment", ["production", "development"])
def test_configured_key_is_used_in_either_form(form: Callable[..., str], environment: str) -> None:
    config = _settings(ENVIRONMENT=environment, JWT_PRIVATE_KEY=form(KEY))

    assert _key_id_of(config) == SIGNER.key_id


def test_configured_key_wins_over_the_key_file(tmp_path: Path) -> None:
    path = tmp_path / "unused.pem"
    config = _settings(JWT_PRIVATE_KEY=private_key_one_line(KEY), JWT_PRIVATE_KEY_FILE=str(path))

    assert _key_id_of(config) == SIGNER.key_id
    assert not path.exists()


def test_production_reads_the_key_file(tmp_path: Path) -> None:
    path = tmp_path / "jwt.pem"
    path.write_text(private_key_pem(KEY), encoding="ascii")

    assert _key_id_of(_settings(ENVIRONMENT="production", JWT_PRIVATE_KEY_FILE=str(path))) == SIGNER.key_id


def test_production_refuses_to_start_without_a_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)

    with pytest.raises(ValueError, match="required in production"):
        _signing_key(_settings(ENVIRONMENT="production"))

    assert list(tmp_path.iterdir()) == [], "production must never create a key"


def test_production_refuses_a_placeholder_key() -> None:
    with pytest.raises(ValueError, match="JWT_PRIVATE_KEY: key is neither PEM nor base64"):
        _signing_key(_settings(ENVIRONMENT="production", JWT_PRIVATE_KEY="change-me"))


def test_production_refuses_a_missing_key_file_and_does_not_create_it(tmp_path: Path) -> None:
    path = tmp_path / "jwt.pem"

    with pytest.raises(ValueError, match="JWT_PRIVATE_KEY_FILE"):
        _signing_key(_settings(ENVIRONMENT="production", JWT_PRIVATE_KEY_FILE=str(path)))

    assert not path.exists()


def test_development_creates_the_key_file_once_and_reuses_it(tmp_path: Path) -> None:
    path = tmp_path / "jwt.pem"
    config = _settings(JWT_PRIVATE_KEY_FILE=str(path))

    first = _key_id_of(config)

    assert path.exists()
    assert _key_id_of(config) == first


def test_development_defaults_to_a_key_file_in_the_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    _signing_key(_settings())

    assert [path.name for path in tmp_path.iterdir()] == [DEV_SIGNING_KEY_FILE]


def test_token_keys_trust_the_own_key_and_the_configured_public_keys() -> None:
    other = TokenSigner(OTHER_KEY)
    config = _settings(
        JWT_PRIVATE_KEY=private_key_one_line(KEY),
        JWT_TRUSTED_PUBLIC_KEYS=[public_key_pem(other.public_key)],
    )

    keys = load_token_keys(*config)

    assert keys.signer.key_id == SIGNER.key_id
    assert keys.verifier.verify(SIGNER.sign(_claims()))["sub"] == USER_ID
    assert keys.verifier.verify(other.sign(_claims()))["sub"] == USER_ID
    assert len(keys.verifier.jwks()["keys"]) == 2
    # Another issuer's key verifies, but its tokens are not this service's own.
    assert keys.local_key_ids == {SIGNER.key_id}


def test_token_keys_count_previous_signing_keys_as_own_and_publish_them() -> None:
    previous, foreign = TokenSigner(OTHER_KEY), TokenSigner(generate_private_key())
    config = _settings(
        JWT_PRIVATE_KEY=private_key_one_line(KEY),
        JWT_PUBLIC_KEYS=[public_key_pem(previous.public_key)],
        JWT_TRUSTED_PUBLIC_KEYS=[public_key_pem(foreign.public_key)],
    )

    keys = load_token_keys(*config)

    assert keys.signer.key_id == SIGNER.key_id, "tokens are still signed with the current key only"
    assert keys.local_key_ids == {SIGNER.key_id, previous.key_id}
    assert keys.verifier.verify(previous.sign(_claims()))["sub"] == USER_ID
    assert [key["kid"] for key in keys.verifier.jwks()["keys"]] == sorted(
        [SIGNER.key_id, previous.key_id, foreign.key_id]
    )


def test_a_key_listed_as_previous_and_trusted_counts_as_own() -> None:
    # The stricter reading wins: such a token needs a session.
    previous = TokenSigner(OTHER_KEY)
    config = _settings(
        JWT_PRIVATE_KEY=private_key_one_line(KEY),
        JWT_PUBLIC_KEYS=[public_key_pem(previous.public_key)],
        JWT_TRUSTED_PUBLIC_KEYS=[public_key_pem(previous.public_key)],
    )

    assert previous.key_id in load_token_keys(*config).local_key_ids


@pytest.mark.parametrize("setting", ["JWT_PUBLIC_KEYS", "JWT_TRUSTED_PUBLIC_KEYS"])
def test_token_keys_name_the_malformed_public_key(setting: str) -> None:
    config = _settings(
        JWT_PRIVATE_KEY=private_key_one_line(KEY),
        **{setting: [public_key_pem(SIGNER.public_key), "change-me"]},
    )

    with pytest.raises(ValueError, match=rf"{setting}\[1\]"):
        load_token_keys(*config)


# ============ Verifying in a service that does not sign ============


def test_a_service_that_only_verifies_trusts_the_configured_public_keys_as_local() -> None:
    previous = TokenSigner(OTHER_KEY)
    config = _settings(JWT_PUBLIC_KEYS=[public_key_pem(SIGNER.public_key), public_key_pem(previous.public_key)])

    keys = load_verification_keys(config.kernel)

    # Tokens of the auth service, under its current key or the one before a rotation: they need a session.
    assert keys.local_key_ids == {SIGNER.key_id, previous.key_id}
    claims = verify_claims(keys, SIGNER.sign(_claims(sid=str(uuid7()))), expected_type=TOKEN_TYPE_ACCESS)
    assert claims.local


def test_a_service_that_only_verifies_falls_back_to_the_development_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The auth service created its development key here; a service started next to it verifies with it.
    monkeypatch.chdir(tmp_path)
    (tmp_path / DEV_SIGNING_KEY_FILE).write_text(private_key_pem(KEY), encoding="ascii")

    keys = load_verification_keys(_settings().kernel)

    assert keys.local_key_ids == {SIGNER.key_id}
    assert [path.name for path in tmp_path.iterdir()] == [DEV_SIGNING_KEY_FILE], "verifying never creates a key"


def test_production_never_falls_back_to_the_development_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / DEV_SIGNING_KEY_FILE).write_text(private_key_pem(KEY), encoding="ascii")

    with pytest.raises(ValueError, match="JWT_PUBLIC_KEYS is required"):
        load_verification_keys(_settings(ENVIRONMENT="production").kernel)


def test_a_service_without_any_key_refuses_to_verify(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)

    with pytest.raises(ValueError, match="JWT_PUBLIC_KEYS is required"):
        load_verification_keys(_settings().kernel)
