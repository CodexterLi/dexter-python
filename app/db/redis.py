"""
Redis connection management

Provides an async Redis client with pooled connections.
"""

from typing import Any
from urllib.parse import urlsplit

from redis import asyncio as aioredis
from redis.asyncio import BlockingConnectionPool, ConnectionPool, SSLConnection

from app.config.settings import settings
from app.core.logging import logger

# How long a command waits for a connection while all of them are in use. A burst of requests gets
# its turn within milliseconds; this runs out when Redis stops answering and every connection is held
# until its command times out (REDIS_TIMEOUT, and again for redis-py's retry), when long blocking
# reads (queue consumers) occupy the whole pool, or when the load stays above what the pool can serve.
# Callers that cannot wait this long bound the call themselves (the rate limiter, /health).
POOL_WAIT_TIMEOUT_SECONDS = 2.0

_redis_client: aioredis.Redis | None = None
_connection_pool: ConnectionPool | None = None


def _normalize_redis_url(url: str) -> str:
    """Use rediss:// when SSL is enabled for URL-based Redis connections."""
    if settings.REDIS_USE_SSL and url.startswith("redis://"):
        return "rediss://" + url.removeprefix("redis://")
    return url


def _pool_from_url(url: str, **options: Any) -> ConnectionPool:
    """Build the pool from REDIS_URL; the error for a malformed one quotes nothing of it.

    An unescaped "/", "#" or "?" in the password ends the server part early. The start of the password
    is then taken for the host and port, which the errors of redis-py and the log would show.
    """
    try:
        parts = urlsplit(url)
        _port = parts.port  # raises for anything but a port number
        malformed = bool(parts.netloc) and "@" in parts.path + parts.query + parts.fragment
    except ValueError:
        malformed = True
    if malformed:
        raise ValueError(
            "REDIS_URL is malformed: expected redis://user:password@host:port/db (or rediss://, unix://), "
            "with special characters percent-encoded (/ as %2F, # as %23, ? as %3F, @ as %40)"
        )
    return BlockingConnectionPool.from_url(url, **options)


def _create_pool() -> ConnectionPool:
    """Build the pool from REDIS_URL, or from the separate connection settings without one."""
    options: dict[str, Any] = {
        "db": settings.REDIS_DB,
        "encoding": "utf-8",
        "decode_responses": False,  # Keep bytes; decode manually at call sites
        "socket_timeout": settings.REDIS_TIMEOUT,
        "socket_connect_timeout": settings.REDIS_TIMEOUT,
        "retry_on_timeout": True,
        "health_check_interval": 30,
        "max_connections": settings.REDIS_POOL_MAX_SIZE,
        "timeout": POOL_WAIT_TIMEOUT_SECONDS,
    }
    if settings.REDIS_URL:
        return _pool_from_url(_normalize_redis_url(settings.REDIS_URL), **options)

    options |= {"host": settings.REDIS_HOST, "port": settings.REDIS_PORT}
    if settings.REDIS_PASSWORD:
        options["password"] = settings.REDIS_PASSWORD
        if settings.REDIS_USERNAME:
            # ACL authentication (Redis 6.0+)
            options["username"] = settings.REDIS_USERNAME
    if settings.REDIS_USE_SSL:
        options["connection_class"] = SSLConnection
    return BlockingConnectionPool(**options)


def _address(pool: ConnectionPool) -> str:
    """Return where the pool connects to, for the log: never the URL, which carries credentials."""
    options = pool.connection_kwargs
    # A URL may leave out the host and port (redis-py then uses these), or name a Unix socket.
    server = options.get("path") or f"{options.get('host', 'localhost')}:{options.get('port', 6379)}"
    return f"{server}/{options['db']}"


async def init_redis() -> aioredis.Redis:
    """
    Initialize the Redis connection.

    Manages connections through a connection pool; supports ACL authentication and SSL.
    """
    global _redis_client, _connection_pool

    if _redis_client is not None:
        return _redis_client

    _connection_pool = _create_pool()
    _redis_client = aioredis.Redis.from_pool(_connection_pool)
    address = _address(_connection_pool)
    try:
        await _redis_client.ping()
    except Exception as e:
        logger.error(f"❌ Redis connection failed: {address}: {e}")
        raise

    logger.info(f"✅ Redis connected: {address} (pool: {_connection_pool.max_connections})")
    return _redis_client


async def close_redis() -> None:
    """Close the Redis connection and connection pool."""
    global _redis_client, _connection_pool

    if _redis_client is not None:
        await _redis_client.aclose()
        _redis_client = None

    if _connection_pool is not None:
        await _connection_pool.disconnect()
        _connection_pool = None

    logger.info("Redis connection closed")


def get_redis() -> aioredis.Redis:
    """Return the Redis client; raises RuntimeError if Redis is not initialized."""
    if _redis_client is None:
        raise RuntimeError("Redis not initialized; call init_redis() first")
    return _redis_client


async def check_redis_health() -> bool:
    """Check whether Redis answers a PING."""
    try:
        return bool(await get_redis().ping())
    except Exception as e:
        logger.error(f"Redis health check failed: {e}")
        return False


async def get_pool_info() -> dict[str, Any]:
    """Return connection pool status info."""
    if _connection_pool is None:
        return {"status": "not_initialized"}

    return {
        "status": "active",
        "max_connections": _connection_pool.max_connections,
        "current_connections": len(_connection_pool._available_connections),
        "in_use_connections": len(_connection_pool._in_use_connections),
    }
