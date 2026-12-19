"""
Redis key base module

Defines the global prefix, TTL constants, and base helper functions.

Key naming convention:
    {prefix}:{namespace}:{resource}:{identifier}

Example:
    dexter:user:sessions:0198f2b4-6b00-7a11-8c42-1d5e7f9a0b21
    dexter:queue:stream:example
    dexter:ratelimit:auth:192.168.1.1
"""

from __future__ import annotations

from enum import StrEnum
from typing import Final

# ============================================================================
# Global prefix
# ============================================================================
PREFIX: Final[str] = "dexter"


# ============================================================================
# TTL constants (seconds)
# ============================================================================
class TTL:
    """
    Redis key TTL constants.

    Grouped by feature for easy lookup and maintenance.

    Example:
        >>> await redis.setex(key, TTL.CACHE_SHORT, data)
    """

    # ==================== General ====================
    SESSION: Final[int] = 3600  # Session: 1 hour
    LOCK: Final[int] = 30  # Lock: 30 seconds

    # ==================== Cache ====================
    CACHE_REALTIME: Final[int] = 10  # Real-time data cache: 10 seconds
    CACHE_SHORT: Final[int] = 300  # Short-term cache: 5 minutes
    CACHE_MEDIUM: Final[int] = 1800  # Medium-term cache: 30 minutes
    CACHE_LONG: Final[int] = 3600  # Long-term cache: 1 hour
    CACHE_DAY: Final[int] = 86400  # Daily cache: 24 hours


# ============================================================================
# Namespace enum
# ============================================================================
class Namespace(StrEnum):
    """
    Redis namespaces.

    Second-level key classification that keeps keys of different features isolated.
    """

    USER = "user"
    AUTH = "auth"
    CACHE = "cache"
    RATELIMIT = "ratelimit"
    QUEUE = "queue"


# ============================================================================
# Helper functions
# ============================================================================
def build_key(*parts: str) -> str:
    """
    Build a Redis key.

    Prepends the global prefix and joins parts with colons.

    Example:
        >>> build_key("queue", "stream", "example")
        "dexter:queue:stream:example"
    """
    return ":".join([PREFIX, *parts])


def build_pattern(*parts: str) -> str:
    """
    Build a Redis key match pattern.

    For use with SCAN/KEYS commands.

    Example:
        >>> build_pattern("user", "sessions", "*")
        "dexter:user:sessions:*"
    """
    return ":".join([PREFIX, *parts])
