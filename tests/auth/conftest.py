"""Fixtures of the auth tests: pinned settings, and a service on the in-memory Redis of tests/conftest.py."""

from collections.abc import Iterator

import fakeredis
import pytest

from app.config.settings import settings
from app.core.security.token_keys import generate_private_key, public_key_pem
from services.auth.config import settings as auth_settings
from services.auth.security.tokens import TokenSigner, get_token_keys
from services.auth.services import AuthService

from .helpers import (
    ACCESS_TOKEN_MINUTES,
    NONCE_TTL_SECONDS,
    REFRESH_TOKEN_DAYS,
    FakeUserRepository,
    build_service,
)


@pytest.fixture(autouse=True)
def pinned_auth_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the settings these tests assert on, whatever the local .env says."""
    monkeypatch.setattr(auth_settings, "ACCESS_TOKEN_EXPIRE_MINUTES", ACCESS_TOKEN_MINUTES)
    monkeypatch.setattr(auth_settings, "REFRESH_TOKEN_EXPIRE_DAYS", REFRESH_TOKEN_DAYS)
    monkeypatch.setattr(auth_settings, "COOKIE_SECURE", False)
    monkeypatch.setattr(auth_settings, "COOKIE_DOMAIN", None)
    monkeypatch.setattr(auth_settings, "SIWE_DOMAIN", "app.example.com")
    monkeypatch.setattr(auth_settings, "SIWE_URI", "https://app.example.com")
    monkeypatch.setattr(auth_settings, "SIWE_STATEMENT", "Sign in to the test app.")
    monkeypatch.setattr(auth_settings, "SIWE_CHAIN_ID", 56)
    monkeypatch.setattr(auth_settings, "SIWE_NONCE_TTL_SECONDS", NONCE_TTL_SECONDS)
    monkeypatch.setattr(auth_settings, "PASSKEY_RP_ID", "localhost")
    monkeypatch.setattr(auth_settings, "PASSKEY_RP_NAME", "Dexter Test")
    monkeypatch.setattr(auth_settings, "PASSKEY_ORIGINS", ["http://localhost:5173"])
    monkeypatch.setattr(auth_settings, "PASSKEY_CHALLENGE_TTL_SECONDS", 300)


@pytest.fixture
def users() -> FakeUserRepository:
    return FakeUserRepository()


@pytest.fixture
def service(redis: fakeredis.FakeAsyncRedis, users: FakeUserRepository) -> AuthService:
    """An AuthService on the in-memory Redis and user repository."""
    return build_service(redis, users)


@pytest.fixture
def trusted_signer() -> Iterator[TokenSigner]:
    """The signer of another backend whose public key this service trusts (JWT_TRUSTED_PUBLIC_KEYS)."""
    signer = TokenSigner(generate_private_key())
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(settings, "JWT_TRUSTED_PUBLIC_KEYS", [public_key_pem(signer.public_key)])
        get_token_keys.cache_clear()
        yield signer
    get_token_keys.cache_clear()


@pytest.fixture
def previous_signer() -> Iterator[TokenSigner]:
    """The key this service signed with before a rotation (JWT_PUBLIC_KEYS)."""
    signer = TokenSigner(generate_private_key())
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(settings, "JWT_PUBLIC_KEYS", [public_key_pem(signer.public_key)])
        get_token_keys.cache_clear()
        yield signer
    get_token_keys.cache_clear()
