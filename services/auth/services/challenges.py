"""
Sign-in challenges

What the server asked a client to sign, waiting for the answer: short-lived and
single use.
"""

from datetime import timedelta

from redis.asyncio import Redis

from services.auth.redis_keys import AuthKeys

# Kinds of challenges. Each sign-in flow has its own, so the challenge of one flow cannot answer another.
CHALLENGE_WALLET_SIGN_IN = "wallet"  # the sign-in message a wallet was asked to sign
CHALLENGE_PASSKEY_REGISTRATION = "passkey_register"  # creating a passkey
CHALLENGE_PASSKEY_SIGN_IN = "passkey_login"  # signing in with one
CHALLENGE_OAUTH_REQUEST = "oauth_request"  # an OAuth authorization request waiting for the user's decision
CHALLENGE_OAUTH_CODE = "oauth_code"  # an OAuth authorization code waiting to be exchanged


class ChallengeStore:
    """Keeps the challenges issued and not yet answered, in Redis."""

    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def put(self, kind: str, challenge_id: str, value: str, ttl: timedelta) -> None:
        """Remember `value` under `kind` and `challenge_id` until `ttl` passes."""
        await self._redis.set(AuthKeys.challenge(kind, challenge_id), value, px=int(ttl.total_seconds() * 1000))

    async def take(self, kind: str, challenge_id: str) -> str | None:
        """Return a challenge and remove it in one step.

        GETDEL reads and deletes in one command, so a challenge can be answered once:
        of two requests answering the same one only one gets it, and a replayed
        answer finds nothing. Returns None when there is none (expired, already
        answered, or never issued).
        """
        value = await self._redis.getdel(AuthKeys.challenge(kind, challenge_id))
        if value is None:
            return None
        return value.decode() if isinstance(value, bytes) else value
