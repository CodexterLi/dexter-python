"""
Rate limiting

A fixed-window request counter in Redis, shared by every worker and replica of
the service. A fixed window allows up to twice the limit across a window
boundary; that is acceptable for keeping floods and password guessing out,
which is all it is for.
"""

from datetime import timedelta

from redis.asyncio import Redis

from app.db.redis_keys import RateLimitKeys

# Counts a request in a fixed window: the first request starts the window, and
# the counter disappears when it ends. Incrementing and setting the expiry in
# one step means a counter can never be left without one, which would lock a
# client out for good.
#
#   KEYS[1] counter    ARGV[1] window (ms)
#
# Returns {count, ms until the window ends}.
_COUNT_REQUEST_SCRIPT = """
local count = redis.call('INCR', KEYS[1])
local ttl = redis.call('PTTL', KEYS[1])
if count == 1 or ttl < 0 then
  redis.call('PEXPIRE', KEYS[1], ARGV[1])
  ttl = tonumber(ARGV[1])
end
return {count, ttl}
"""


class RateLimiter:
    """Fixed-window request counter in Redis."""

    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def allow(self, rule: str, client: str, limit: int, window: timedelta) -> tuple[bool, timedelta]:
        """Count one request of `client` under `rule`.

        Returns:
            (allowed, retry_after): whether the request is within `limit` requests
            per `window`, and how long until the window ends.
        """
        count_request = self._redis.register_script(_COUNT_REQUEST_SCRIPT)
        count, ttl_ms = await count_request(
            keys=[RateLimitKeys.counter(rule, client)], args=[int(window.total_seconds() * 1000)]
        )
        return int(count) <= limit, timedelta(milliseconds=int(ttl_ms))
