"""
Login sessions

A session is one login. Tokens name their session in the "sid" claim, so ending
the session (logout, revocation, a refresh token presented twice) invalidates
every token issued for it, however long they still have to live.

Redis layout:
    SessionKeys.session(id)      Hash: user_id, refresh_id, prev_refresh_id, rotated_at.
                                 Expires with the refresh token lifetime.
    UserKeys.sessions(user_id)   Sorted set of the user's session IDs scored by expiry time (ms),
                                 which is what lets every session of one user be ended at once.
"""

from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from redis.asyncio import Redis

from app.core.time import utc_now
from app.db.redis_keys import SESSION_FIELD_USER_ID, SessionKeys
from services.auth.redis_keys import UserKeys
from services.auth.services.exceptions import RefreshTokenReusedException, SessionNotFoundException

# How long the previous refresh token of a session stays usable after a rotation.
# Two requests that refresh at the same moment (two browser tabs, a retry) both
# hold the old token; within the grace period the loser of that race joins the
# winner's rotation instead of being taken for a thief and losing the session.
REFRESH_REUSE_GRACE = timedelta(seconds=10)

# Fields of the session hash.
_FIELD_USER_ID = SESSION_FIELD_USER_ID
_FIELD_REFRESH_ID = "refresh_id"
_FIELD_PREV_REFRESH_ID = "prev_refresh_id"
_FIELD_ROTATED_AT = "rotated_at"

# Outcomes of _ROTATE_SESSION_SCRIPT.
_ROTATE_GONE = 0
_ROTATE_OK = 1
_ROTATE_REPLAY = -1

# Swaps the refresh ID of a session atomically, so two concurrent refreshes can
# never both rotate.
#
#   KEYS[1] session hash            KEYS[2] the user's session index
#   ARGV[1] presented refresh ID    ARGV[2] next refresh ID    ARGV[3] now (ms)
#   ARGV[4] ttl (ms)                ARGV[5] reuse grace (ms)   ARGV[6] session ID
#
# Returns {1, refresh ID to issue}, {0, ""} when the session is gone, or
# {-1, ""} after deleting a session whose old refresh token came back.
_ROTATE_SESSION_SCRIPT = """
local s = redis.call('HMGET', KEYS[1], 'refresh_id', 'prev_refresh_id', 'rotated_at')
if not s[1] then
  return {0, ''}
end
if s[1] == ARGV[1] then
  redis.call('HSET', KEYS[1], 'refresh_id', ARGV[2], 'prev_refresh_id', ARGV[1], 'rotated_at', ARGV[3])
  redis.call('PEXPIRE', KEYS[1], ARGV[4])
  redis.call('ZADD', KEYS[2], tonumber(ARGV[3]) + tonumber(ARGV[4]), ARGV[6])
  redis.call('PEXPIRE', KEYS[2], ARGV[4])
  return {1, ARGV[2]}
end
if s[2] == ARGV[1] and s[3] and tonumber(ARGV[3]) - tonumber(s[3]) <= tonumber(ARGV[5]) then
  return {1, s[1]}
end
redis.call('DEL', KEYS[1])
redis.call('ZREM', KEYS[2], ARGV[6])
return {-1, ''}
"""

# Deletes every session listed in a user's index and the index itself in one
# step, so a session created meanwhile is either deleted too or survives with
# its index entry.
#
#   KEYS[1] the user's session index    ARGV[1] session key prefix
_DELETE_USER_SESSIONS_SCRIPT = """
local ids = redis.call('ZRANGE', KEYS[1], 0, -1)
for _, id in ipairs(ids) do
  redis.call('DEL', ARGV[1] .. id)
end
redis.call('DEL', KEYS[1])
return #ids
"""


@dataclass(frozen=True)
class Session:
    """One login."""

    id: UUID
    user_id: UUID
    # The ID ("jti") of the one refresh token the session currently accepts.
    # It changes every time the tokens are refreshed.
    refresh_id: str


class SessionStore:
    """Keeps the sessions tokens are checked against, in Redis."""

    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def create(self, session: Session, ttl: timedelta) -> None:
        """Store a new session that ends after `ttl` unless it is refreshed."""
        now_ms = _now_ms()
        ttl_ms = _milliseconds(ttl)
        key, index = SessionKeys.session(session.id), UserKeys.sessions(session.user_id)

        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.hset(key, mapping={_FIELD_USER_ID: str(session.user_id), _FIELD_REFRESH_ID: session.refresh_id})
            pipe.pexpire(key, ttl_ms)
            pipe.zadd(index, {str(session.id): now_ms + ttl_ms})
            # Entries of sessions that expired on their own are dropped here, so the index stays small.
            pipe.zremrangebyscore(index, "-inf", f"({now_ms}")
            pipe.pexpire(index, ttl_ms)
            await pipe.execute()

    async def get(self, session_id: UUID) -> Session | None:
        """Return the session, or None when it expired, was logged out or revoked."""
        user_id, refresh_id = await self._redis.hmget(
            SessionKeys.session(session_id), [_FIELD_USER_ID, _FIELD_REFRESH_ID]
        )
        if not user_id:
            return None
        return Session(id=session_id, user_id=UUID(_text(user_id)), refresh_id=_text(refresh_id or ""))

    async def rotate(self, session_id: UUID, user_id: UUID, presented: str, next_id: str, ttl: timedelta) -> str:
        """Exchange the refresh token of a session.

        When `presented` is the refresh ID the session currently accepts, `next_id`
        replaces it and the session lives for another `ttl`. Returns the refresh ID
        the new refresh token must carry: `next_id`, or the ID a concurrent rotation
        already installed when `presented` was replaced less than REFRESH_REUSE_GRACE ago.

        Raises:
            RefreshTokenReusedException: any other presented ID is a refresh token
                used twice; the session has been deleted.
            SessionNotFoundException: the session no longer exists.
        """
        rotate = self._redis.register_script(_ROTATE_SESSION_SCRIPT)
        outcome, current = await rotate(
            keys=[SessionKeys.session(session_id), UserKeys.sessions(user_id)],
            args=[
                presented,
                next_id,
                _now_ms(),
                _milliseconds(ttl),
                _milliseconds(REFRESH_REUSE_GRACE),
                str(session_id),
            ],
        )

        if outcome == _ROTATE_OK:
            return _text(current)
        if outcome == _ROTATE_GONE:
            raise SessionNotFoundException()
        if outcome == _ROTATE_REPLAY:
            raise RefreshTokenReusedException()
        raise RuntimeError(f"Unexpected outcome of the session rotation script: {outcome!r}")

    async def delete(self, user_id: UUID, session_id: UUID) -> None:
        """End one session. Deleting a session that is already gone is not an error."""
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.delete(SessionKeys.session(session_id))
            pipe.zrem(UserKeys.sessions(user_id), str(session_id))
            await pipe.execute()

    async def delete_by_user(self, user_id: UUID) -> int:
        """End every session of a user and return how many there were."""
        delete_sessions = self._redis.register_script(_DELETE_USER_SESSIONS_SCRIPT)
        return int(await delete_sessions(keys=[UserKeys.sessions(user_id)], args=[SessionKeys.session_prefix()]))


def _now_ms() -> int:
    return int(utc_now().timestamp() * 1000)


def _milliseconds(duration: timedelta) -> int:
    return int(duration.total_seconds() * 1000)


def _text(value: bytes | str) -> str:
    """Decode a Redis reply; the shared client returns bytes."""
    return value.decode() if isinstance(value, bytes) else value
