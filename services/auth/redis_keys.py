"""
Redis keys of the authentication service

Key structure:
    dexter:auth:challenge:{kind}:{id}      # One pending sign-in challenge (String)
    dexter:auth:oauth_client:{digest}      # One fetched OAuth client metadata document (String, JSON)
    dexter:user:sessions:{user_id}         # Index of a user's login sessions (Sorted Set)

The login sessions themselves are read by every service: their keys are
app.db.redis_keys.SessionKeys (dexter:auth:session:{session_id}).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.db.redis_keys.base import Namespace, build_key, build_pattern

if TYPE_CHECKING:
    from uuid import UUID


class AuthKeys:
    """
    Authentication key generators.

    Example:
        >>> from services.auth.redis_keys import AuthKeys
        >>> challenge_key = AuthKeys.challenge(kind, challenge_id)
    """

    _NS = Namespace.AUTH.value

    @classmethod
    def challenge(cls, kind: str, challenge_id: str) -> str:
        """What the server asked a client to sign, until it is answered or expires (String).

        Args:
            kind: The sign-in flow the challenge belongs to; flows do not share IDs
            challenge_id: The value the answer carries back (a wallet nonce, a WebAuthn challenge)
        """
        return build_key(cls._NS, "challenge", kind, challenge_id)

    @classmethod
    def oauth_client(cls, digest: str) -> str:
        """A checked OAuth client metadata document, cached for as long as its server allows (String, JSON).

        Args:
            digest: SHA-256 of the client ID in hex; the ID itself is a URL of any length
        """
        return build_key(cls._NS, "oauth_client", digest)


class UserKeys:
    """
    User key generators.

    Example:
        >>> from services.auth.redis_keys import UserKeys
        >>> sessions_key = UserKeys.sessions(user.id)
    """

    _NS = Namespace.USER.value

    @classmethod
    def sessions(cls, user_id: UUID) -> str:
        """IDs of all login sessions of a user, scored by expiry time in ms (Sorted Set)."""
        return build_key(cls._NS, "sessions", str(user_id))

    # ==================== Pattern generators ====================

    @classmethod
    def pattern_sessions(cls) -> str:
        """Match all user session keys."""
        return build_pattern(cls._NS, "sessions", "*")
