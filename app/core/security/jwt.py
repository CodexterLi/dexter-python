"""
JWT tokens, signed with EdDSA (Ed25519): the verifying side, shared by every service.

Only services/auth holds a private key and signs (services.auth.security.tokens);
every service verifies with public keys, the ones services/auth serves as a JWK
Set at JWKS_PATH. The algorithm, the claim names, the token types and the key-ID
rule are shared with the Go backends (docs/api/contract.yaml, x-contract.jwt), so a
token issued by one backend can be verified by another that trusts its public key.

A token also names the login session it belongs to ("sid"). The sessions live in
the Redis every service of the deployment shares, so each one can tell whether
the session is still alive (app.http.auth); verifiers outside it ignore the claim.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any
from uuid import UUID

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import BaseModel

from app.config.settings import Settings, settings
from app.core.logging import logger
from app.core.security.token_keys import key_id, parse_private_key, parse_public_key, public_key_x

ALGORITHM = "EdDSA"
JWKS_PATH = "/.well-known/jwks.json"

CLAIM_ISSUER = "iss"
CLAIM_SUBJECT = "sub"  # the user ID
CLAIM_EXPIRES_AT = "exp"
CLAIM_ISSUED_AT = "iat"
CLAIM_TOKEN_TYPE = "token_type"
CLAIM_SESSION_ID = "sid"  # the login session the token belongs to
CLAIM_TOKEN_ID = "jti"  # only refresh tokens carry one: they are single use
# Only the tokens of an OAuth grant carry these three (services.auth.services.oauth).
CLAIM_AUDIENCE = "aud"  # what the token opens: the URL of the MCP endpoint
CLAIM_CLIENT_ID = "client_id"  # the OAuth client the user granted access to
CLAIM_SCOPE = "scope"

TOKEN_TYPE_ACCESS = "access"
TOKEN_TYPE_REFRESH = "refresh"
# Tokens of an OAuth grant. They have types of their own so that neither kind passes
# for the other: these open the MCP endpoint only, session tokens everything but it.
TOKEN_TYPE_MCP_ACCESS = "mcp_access"
TOKEN_TYPE_MCP_REFRESH = "mcp_refresh"

# Where services/auth creates a development signing key when the configuration names none, and
# where the other services look for its public half outside production. *.pem is git-ignored.
DEV_SIGNING_KEY_FILE = "jwt.dev.pem"


class TokenData(BaseModel):
    """Claims every token carries."""

    iss: str | None = None
    sub: str | None = None
    exp: int | None = None
    iat: int | None = None
    token_type: str | None = None


@dataclass(frozen=True)
class TokenClaims:
    """What a verified token says about its holder."""

    user_id: UUID  # from "sub"
    token_type: str
    session_id: UUID | None  # from "sid"; None when the token names no session
    token_id: str | None  # from "jti"; set on refresh tokens
    # Whether services/auth signed the token (with its current key or one it used
    # before a rotation), as opposed to another issuer's key this deployment trusts.
    # Only local tokens are checked against a session.
    local: bool
    client_id: str | None = None  # from "client_id"; set on the tokens of an OAuth grant
    scope: str | None = None  # from "scope"; set on the tokens of an OAuth grant


class TokenVerifier:
    """Verifies tokens of one issuer against a set of trusted public keys."""

    def __init__(self, issuer: str, keys: Iterable[Ed25519PublicKey]) -> None:
        if not issuer:
            raise ValueError("issuer is required")
        self._issuer = issuer
        self._keys = {key_id(key): key for key in keys}
        if not self._keys:
            raise ValueError("at least one public key is required")

    def verify(self, token: str) -> dict[str, Any]:
        """Return the claims of a valid token.

        Checks the algorithm, the signature (with the key the header names),
        the issuer and the expiry; an "iat" in the future is rejected too. A
        token issued for an audience is rejected: see `verify_key`.

        Raises:
            jwt.InvalidTokenError: the token fails any of those checks.
        """
        _kid, claims = self.verify_key(token)
        return claims

    def verify_key(self, token: str, *, audience: str | None = None) -> tuple[str, dict[str, Any]]:
        """Verify a token like `verify` and also return the ID of the key it was signed with.

        An issuer uses the key ID to tell its own tokens from those of another key it trusts.

        `audience` is what the token must have been issued for ("aud", a string
        or a list that contains it). Without one, a token that names an audience
        is rejected: it was issued for something else.

        Raises:
            jwt.InvalidTokenError: the token fails any of the checks.
        """
        kid = jwt.get_unverified_header(token).get("kid")
        key = self._keys.get(kid) if isinstance(kid, str) else None
        if key is None or not isinstance(kid, str):
            raise jwt.InvalidTokenError("Token is not signed with a trusted key")

        claims = jwt.decode(
            token,
            key,
            algorithms=[ALGORITHM],
            issuer=self._issuer,
            audience=audience,
            options={"require": [CLAIM_EXPIRES_AT, CLAIM_ISSUER, CLAIM_SUBJECT, CLAIM_TOKEN_TYPE]},
        )
        return kid, claims

    def jwks(self) -> dict[str, list[dict[str, str]]]:
        """Return the trusted public keys as a JWK Set (RFC 7517), ordered by key ID."""
        return {
            "keys": [
                {"kty": "OKP", "crv": "Ed25519", "x": public_key_x(key), "kid": kid, "use": "sig", "alg": ALGORITHM}
                for kid, key in sorted(self._keys.items())
            ]
        }


@dataclass(frozen=True)
class VerificationKeys:
    """The verifier of the tokens a service accepts, and which of its keys are this deployment's own."""

    verifier: TokenVerifier
    # IDs of the keys services/auth signs with or signed with before a rotation. A token
    # under one of them is this deployment's own, so it must name a live session.
    local_key_ids: frozenset[str]


def load_verification_keys(config: Settings, own_keys: Sequence[Ed25519PublicKey] = ()) -> VerificationKeys:
    """Build the verifier from the configuration.

    The local keys are `own_keys` (services/auth passes the key it signs with) and
    JWT_PUBLIC_KEYS; the keys of other issuers are JWT_TRUSTED_PUBLIC_KEYS. A key
    listed both as local and as trusted counts as local. Outside production, with
    no local key at all, the public half of the development key services/auth
    creates (DEV_SIGNING_KEY_FILE) stands in, so a service started next to it
    verifies its tokens without setup.

    Raises:
        ValueError: a configured public key is malformed, or there is no key to verify with.
    """
    local = [*own_keys, *_parse_public_keys("JWT_PUBLIC_KEYS", config.JWT_PUBLIC_KEYS)]
    if not local and config.ENVIRONMENT != "production":
        local = _development_public_keys()
    trusted = _parse_public_keys("JWT_TRUSTED_PUBLIC_KEYS", config.JWT_TRUSTED_PUBLIC_KEYS)
    if not local and not trusted:
        raise ValueError(
            "JWT_PUBLIC_KEYS is required: the public key of services/auth, "
            f"as its {JWKS_PATH} lists it or `make jwt-key` printed it"
        )
    return VerificationKeys(
        verifier=TokenVerifier(config.JWT_ISSUER, [*local, *trusted]),
        local_key_ids=frozenset(key_id(key) for key in local),
    )


def _development_public_keys() -> list[Ed25519PublicKey]:
    """The public half of the development signing key, when services/auth has created one here."""
    path = Path(DEV_SIGNING_KEY_FILE)
    try:
        key = parse_private_key(path.read_text(encoding="ascii")).public_key()
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as e:
        raise ValueError(f"{path}: {e}") from None
    logger.warning(f"Verifying tokens with the development key at {path}; set JWT_PUBLIC_KEYS outside development")
    return [key]


def _parse_public_keys(setting: str, texts: Iterable[str]) -> list[Ed25519PublicKey]:
    """Read the public keys of one setting, naming the entry that is malformed."""
    keys = []
    for index, text in enumerate(texts):
        try:
            keys.append(parse_public_key(text))
        except ValueError as e:
            raise ValueError(f"{setting}[{index}]: {e}") from None
    return keys


@cache
def get_verification_keys() -> VerificationKeys:
    """Return the process-wide verification keys, loading them on first use."""
    return load_verification_keys(settings)


def verify_token(token: str, *, expected_type: str, audience: str | None = None) -> TokenClaims:
    """Verify a token with the process-wide keys; see `verify_claims`."""
    return verify_claims(get_verification_keys(), token, expected_type=expected_type, audience=audience)


def verify_claims(
    keys: VerificationKeys, token: str, *, expected_type: str, audience: str | None = None
) -> TokenClaims:
    """Verify a token of the expected type and return who it was issued to and for which session.

    `audience` is what the token must have been issued for; see `TokenVerifier.verify_key`.

    A token signed with a local key, the current one of services/auth or one from
    before a rotation, must name its session. A token signed with another issuer's
    trusted key may carry a session ID too, but it means nothing here unless it is
    one of this deployment's sessions, so it is optional.

    Raises:
        jwt.InvalidTokenError: the token is invalid, not of the expected type, its
            subject is not a user ID, or it is a local token that names no session.
    """
    kid, payload = keys.verifier.verify_key(token, audience=audience)
    # A refresh token must never pass as an access token, nor the reverse.
    if payload.get(CLAIM_TOKEN_TYPE) != expected_type:
        raise jwt.InvalidTokenError("Token type mismatch")

    user_id = _as_uuid(payload.get(CLAIM_SUBJECT))
    if user_id is None:
        raise jwt.InvalidTokenError("Token subject is not a user ID")

    local = kid in keys.local_key_ids
    session_id = _as_uuid(payload.get(CLAIM_SESSION_ID))
    if session_id is None and local:
        raise jwt.InvalidTokenError("Token names no session")

    token_id = payload.get(CLAIM_TOKEN_ID)
    return TokenClaims(
        user_id=user_id,
        token_type=expected_type,
        session_id=session_id,
        token_id=token_id if isinstance(token_id, str) and token_id else None,
        local=local,
        client_id=_as_text(payload.get(CLAIM_CLIENT_ID)),
        scope=_as_text(payload.get(CLAIM_SCOPE)),
    )


def _as_text(value: Any) -> str | None:
    """Return a claim as a non-empty string, or None when it is absent or not one."""
    return value if isinstance(value, str) and value else None


def _as_uuid(value: Any) -> UUID | None:
    """Return a claim as a UUID, or None when it is absent or not one."""
    if not isinstance(value, str):
        return None
    try:
        return UUID(value)
    except ValueError:
        return None
