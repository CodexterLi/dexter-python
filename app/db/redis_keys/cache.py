"""
Redis keys for Cache / RateLimit / Queue

Manages key generation per namespace.

Key structure:
    dexter:cache:prompt:{prompt_id}        # Prompt cache (Hash)
    dexter:cache:apikey:{key_hash}         # API key cache (String)
    dexter:ratelimit:{rule}:{client}       # Rate limit counter of one window (String)
    dexter:queue:stream:{name}             # Queue stream (Stream)
"""

from __future__ import annotations

from app.db.redis_keys.base import Namespace, build_key, build_pattern


class CacheKeys:
    """
    Cache key generators.

    Example:
        >>> from app.db.redis_keys import CacheKeys, TTL
        >>> prompt_key = CacheKeys.prompt(123)
        >>> await redis.setex(prompt_key, TTL.CACHE_LONG, data)
    """

    _NS = Namespace.CACHE.value

    # ==================== Prompt cache ====================

    @classmethod
    def prompt(cls, prompt_id: int | str) -> str:
        """Prompt cache (Hash)."""
        return build_key(cls._NS, "prompt", str(prompt_id))

    # ==================== API key cache ====================

    @classmethod
    def api_key(cls, key_hash: str) -> str:
        """API key cache (String, JSON metadata)."""
        return build_key(cls._NS, "apikey", key_hash)

    # ==================== Generic cache ====================

    @classmethod
    def generic(cls, category: str, identifier: str) -> str:
        """
        Generic cache key.

        For ad-hoc or infrequently used cache scenarios.
        """
        return build_key(cls._NS, category, identifier)

    # ==================== Pattern generators ====================

    @classmethod
    def pattern_prompts(cls) -> str:
        """Match all prompt cache keys."""
        return build_pattern(cls._NS, "prompt", "*")


class RateLimitKeys:
    """
    Rate limit key generators.

    Example:
        >>> from app.db.redis_keys import RateLimitKeys
        >>> limit_key = RateLimitKeys.counter("auth", "192.168.1.1")
    """

    _NS = Namespace.RATELIMIT.value

    @classmethod
    def counter(cls, rule: str, client: str) -> str:
        """
        Request counter of the current window (String, INCR); it expires when the window ends.

        Args:
            rule: Name of the rate limit rule; each rule keeps its own counters
            client: Who is being limited (the client IP)
        """
        return build_key(cls._NS, rule, client)

    # ==================== Pattern generators ====================

    @classmethod
    def pattern_by_rule(cls, rule: str) -> str:
        """Match the counters of every client under one rule."""
        return build_pattern(cls._NS, rule, "*")


class QueueKeys:
    """
    Queue (Redis Streams) key generators.

    For the internal Redis Streams consumer framework.

    Example:
        >>> from app.db.redis_keys import QueueKeys
        >>> stream_key = QueueKeys.stream("example")
    """

    _NS = Namespace.QUEUE.value

    @classmethod
    def stream(cls, stream_name: str) -> str:
        """Queue stream key (Stream)."""
        return build_key(cls._NS, "stream", stream_name)

    @classmethod
    def consumer_group(cls, stream_name: str) -> str:
        """Consumer group name."""
        return f"{stream_name}-consumer-group"

    @classmethod
    def dlq(cls, stream_name: str) -> str:
        """Dead letter queue key (Stream)."""
        return build_key(cls._NS, "dlq", stream_name)

    @classmethod
    def consumer_name(cls, stream_name: str, instance_id: str) -> str:
        """Consumer instance name."""
        return f"{stream_name}-consumer-{instance_id}"
