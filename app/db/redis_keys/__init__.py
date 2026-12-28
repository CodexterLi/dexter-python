"""
Unified Redis key management package

All Redis key definitions live in this package, ensuring:
- Unified prefix: dexter:
- Type safety: keys are generated via methods
- One file per concern shared by the services: sessions, cache, rate limits, queues.
  A service keeps the keys only it uses in its own package (services/auth/redis_keys.py).

Key naming convention:
    {prefix}:{namespace}:{resource}:{identifier}

Example:
    dexter:cache:item:123
    dexter:auth:session:0198f2b5-10aa-7c55-b0d3-4e6f8a1c2d33
    dexter:ratelimit:auth:192.168.1.1

Usage:

    from app.db.redis_keys import CacheKeys, TTL

    cache_key = CacheKeys.generic("item", "123")
    await redis.setex(cache_key, TTL.CACHE_LONG, data)

Package layout:
    redis_keys/
    ├── __init__.py       # Exports all key classes
    ├── base.py           # PREFIX, TTL, Namespace, helper functions
    ├── session.py        # SessionKeys (login sessions, read by every service)
    └── cache.py          # CacheKeys, RateLimitKeys, QueueKeys
"""

from app.db.redis_keys.base import PREFIX, TTL, Namespace, build_key, build_pattern
from app.db.redis_keys.cache import CacheKeys, QueueKeys, RateLimitKeys
from app.db.redis_keys.session import SESSION_FIELD_USER_ID, SessionKeys

__all__ = [
    "PREFIX",
    "SESSION_FIELD_USER_ID",
    "TTL",
    "CacheKeys",
    "Namespace",
    "QueueKeys",
    "RateLimitKeys",
    "SessionKeys",
    "build_key",
    "build_pattern",
]
