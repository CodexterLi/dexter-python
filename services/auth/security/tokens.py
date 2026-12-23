"""
Token signing: services/auth is the one issuer of this deployment.

It signs with its Ed25519 private key; every service, this one included,
verifies with public keys (app.core.security.jwt). This service's verifier
also knows the key it signs with, which the others learn from JWT_PUBLIC_KEYS
or from the JWK Set it serves at JWKS_PATH.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from functools import cache
from pathlib import Path
from typing import Any
from uuid import UUID

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.config.settings import Settings as KernelSettings
from app.config.settings import settings as kernel_settings
from app.core.logging import logger
from app.core.security.jwt import (
    ALGORITHM,
    CLAIM_EXPIRES_AT,
    CLAIM_ISSUED_AT,
    CLAIM_ISSUER,
    CLAIM_SESSION_ID,
    CLAIM_SUBJECT,
    CLAIM_TOKEN_ID,
    CLAIM_TOKEN_TYPE,
    DEV_SIGNING_KEY_FILE,
    TOKEN_TYPE_ACCESS,
    TOKEN_TYPE_REFRESH,
    TokenClaims,
    VerificationKeys,
    load_verification_keys,
    verify_claims,
)
from app.core.security.token_keys import key_id, load_or_create_private_key, parse_private_key
from app.core.time import utc_now
from services.auth.config import Settings, settings


class TokenSigner:
    """Signs tokens with one Ed25519 private key."""

    def __init__(self, key: Ed25519PrivateKey) -> None:
        self._key = key
        self.public_key = key.public_key()
        self.key_id = key_id(self.public_key)

    def sign(self, claims: Mapping[str, Any]) -> str:
        """Return a signed token carrying `claims`; the header names the key by its ID."""
        return jwt.encode(dict(claims), self._key, algorithm=ALGORITHM, headers={"kid": self.key_id})


@dataclass(frozen=True)
class TokenKeys(VerificationKeys):
    """The signer of the tokens this service issues, next to the verifier of the ones it accepts."""

    signer: TokenSigner


def load_signing_key(config: Settings, *, environment: str) -> Ed25519PrivateKey:
    """Return the Ed25519 key tokens are signed with.

    JWT_PRIVATE_KEY wins over JWT_PRIVATE_KEY_FILE. In production one of them
    must provide a key (`environment` is the kernel's ENVIRONMENT): a missing or malformed key is an error, so a deployment
    can never run on a placeholder. Elsewhere a key is created once at the
    configured file (or DEV_SIGNING_KEY_FILE) and reused, so sessions survive
    restarts without any setup.

    Raises:
        ValueError: no usable key is configured.
    """
    if config.JWT_PRIVATE_KEY:
        try:
            return parse_private_key(config.JWT_PRIVATE_KEY)
        except ValueError as e:
            raise ValueError(f"JWT_PRIVATE_KEY: {e}") from None

    path = config.JWT_PRIVATE_KEY_FILE
    if environment == "production":
        if not path:
            raise ValueError("JWT_PRIVATE_KEY or JWT_PRIVATE_KEY_FILE is required in production")
        try:
            return parse_private_key(Path(path).read_text(encoding="ascii"))
        except (OSError, ValueError) as e:
            raise ValueError(f"JWT_PRIVATE_KEY_FILE {path}: {e}") from None

    try:
        key, created = load_or_create_private_key(path or DEV_SIGNING_KEY_FILE)
    except (OSError, ValueError) as e:
        raise ValueError(f"JWT_PRIVATE_KEY_FILE: {e}") from None
    if created:
        logger.warning(
            f"Created a development JWT signing key at {path or DEV_SIGNING_KEY_FILE}; "
            "set JWT_PRIVATE_KEY or JWT_PRIVATE_KEY_FILE in production"
        )
    return key


def load_token_keys(config: Settings, kernel: KernelSettings) -> TokenKeys:
    """Build the signer and the verifier from the configuration.

    The verifier accepts tokens signed with this service's own key, with the keys
    it signed with before a rotation (JWT_PUBLIC_KEYS) and with the keys of other
    issuers (JWT_TRUSTED_PUBLIC_KEYS); see app.core.security.jwt.load_verification_keys.

    Raises:
        ValueError: the signing key or a configured public key is missing or malformed.
    """
    signer = TokenSigner(load_signing_key(config, environment=kernel.ENVIRONMENT))
    keys = load_verification_keys(kernel, own_keys=[signer.public_key])
    return TokenKeys(verifier=keys.verifier, local_key_ids=keys.local_key_ids, signer=signer)


@cache
def get_token_keys() -> TokenKeys:
    """Return the process-wide token keys, loading them on first use."""
    return load_token_keys(settings, kernel_settings)


def create_access_token(subject: str, expires_delta: timedelta | None = None, *, session_id: UUID | None = None) -> str:
    """Create an access token for `subject`, the user ID, belonging to the session `session_id`."""
    lifetime = expires_delta or timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    return issue_token(subject, TOKEN_TYPE_ACCESS, lifetime, session_id=session_id)


def create_refresh_token(
    subject: str,
    expires_delta: timedelta | None = None,
    *,
    session_id: UUID | None = None,
    token_id: str | None = None,
) -> str:
    """Create a refresh token for `subject`, the user ID.

    `token_id` is the refresh ID the session `session_id` accepts; exchanging the
    token replaces it, which is what makes a refresh token single use.
    """
    lifetime = expires_delta or timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)
    return issue_token(subject, TOKEN_TYPE_REFRESH, lifetime, session_id=session_id, token_id=token_id)


def issue_token(
    subject: str,
    token_type: str,
    lifetime: timedelta,
    *,
    session_id: UUID | None = None,
    token_id: str | None = None,
    claims: Mapping[str, Any] | None = None,
) -> str:
    """Sign a token of any type for `subject`, the user ID.

    `claims` are added to the ones every token carries; a claim without a value is left out.
    """
    now = utc_now()
    payload: dict[str, Any] = {
        CLAIM_ISSUER: kernel_settings.JWT_ISSUER,
        CLAIM_SUBJECT: subject,
        CLAIM_ISSUED_AT: now,
        CLAIM_EXPIRES_AT: now + lifetime,
        CLAIM_TOKEN_TYPE: token_type,
    }
    if session_id is not None:
        payload[CLAIM_SESSION_ID] = str(session_id)
    if token_id is not None:
        payload[CLAIM_TOKEN_ID] = token_id
    payload.update({name: value for name, value in (claims or {}).items() if value is not None})
    return get_token_keys().signer.sign(payload)


def decode_token(token: str, *, expected_type: str | None = None) -> dict[str, Any]:
    """Verify a token and return its claims, optionally requiring a token type.

    Raises:
        jwt.InvalidTokenError: the token is invalid, or not of the expected type.
    """
    payload = get_token_keys().verifier.verify(token)
    # A refresh token must never pass as an access token, nor the reverse.
    if expected_type is not None and payload.get(CLAIM_TOKEN_TYPE) != expected_type:
        raise jwt.InvalidTokenError("Token type mismatch")
    return payload


def verify_token(token: str, *, expected_type: str, audience: str | None = None) -> TokenClaims:
    """Verify a token with this service's keys; see app.core.security.jwt.verify_claims.

    Raises:
        jwt.InvalidTokenError: the token is invalid, not of the expected type, its
            subject is not a user ID, or it is a local token that names no session.
    """
    return verify_claims(get_token_keys(), token, expected_type=expected_type, audience=audience)
