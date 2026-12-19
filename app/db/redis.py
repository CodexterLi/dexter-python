"""
Redis connection management

Provides an async Redis client with pooled connections.
"""

from typing import Any

from redis import asyncio as aioredis
from redis.asyncio.connection import ConnectionPool, SSLConnection

from app.config.settings import settings
from app.core.logging import logger

# Global Redis client instance
_redis_client: aioredis.Redis | None = None
_connection_pool: ConnectionPool | None = None


def _normalize_redis_url(url: str) -> str:
    """Use rediss:// when SSL is enabled for URL-based Redis connections."""
    if settings.REDIS_USE_SSL and url.startswith("redis://"):
        return "rediss://" + url.removeprefix("redis://")
    return url


async def init_redis() -> aioredis.Redis:
    """
    Initialize the Redis connection.

    Manages connections through a connection pool; supports ACL authentication and SSL.
    """
    global _redis_client, _connection_pool

    if _redis_client is not None:
        return _redis_client

    try:
        if settings.REDIS_URL:
            _redis_client = aioredis.from_url(
                _normalize_redis_url(settings.REDIS_URL),
                db=settings.REDIS_DB,
                encoding="utf-8",
                decode_responses=False,
                socket_timeout=settings.REDIS_TIMEOUT,
                socket_connect_timeout=settings.REDIS_TIMEOUT,
                retry_on_timeout=True,
                health_check_interval=30,
                max_connections=settings.REDIS_POOL_MAX_SIZE,
            )
            _connection_pool = _redis_client.connection_pool
            await _redis_client.ping()
            logger.info(f"✅ Redis connected: {settings.REDIS_HOST}:{settings.REDIS_PORT}/{settings.REDIS_DB}")
            return _redis_client

        # 1. Build the connection pool config
        pool_config: dict[str, Any] = {
            "host": settings.REDIS_HOST,
            "port": settings.REDIS_PORT,
            "db": settings.REDIS_DB,
            "encoding": "utf-8",
            "decode_responses": False,  # Keep bytes; decode manually at call sites
            "socket_timeout": settings.REDIS_TIMEOUT,
            "socket_connect_timeout": settings.REDIS_TIMEOUT,
            "retry_on_timeout": True,
            "health_check_interval": 30,
            "max_connections": settings.REDIS_POOL_MAX_SIZE,
        }

        # 2. Authentication config
        if settings.REDIS_USERNAME and settings.REDIS_PASSWORD:
            # ACL authentication (Redis 6.0+)
            pool_config["username"] = settings.REDIS_USERNAME
            pool_config["password"] = settings.REDIS_PASSWORD
        elif settings.REDIS_PASSWORD:
            # Legacy password authentication
            pool_config["password"] = settings.REDIS_PASSWORD

        # 3. SSL config
        if settings.REDIS_USE_SSL:
            pool_config["connection_class"] = SSLConnection

        # 4. Create the connection pool
        _connection_pool = ConnectionPool(**pool_config)

        # 5. Create the Redis client
        _redis_client = aioredis.Redis(connection_pool=_connection_pool)

        # 6. Test the connection
        await _redis_client.ping()

        logger.info(
            f"✅ Redis connected: {settings.REDIS_HOST}:{settings.REDIS_PORT}/{settings.REDIS_DB} "
            f"(pool: {settings.REDIS_POOL_MAX_SIZE})"
        )

        return _redis_client

    except Exception as e:
        logger.error(f"❌ Redis connection failed: {e}")
        logger.error(f"   Config: host={settings.REDIS_HOST}, port={settings.REDIS_PORT}, db={settings.REDIS_DB}")
        raise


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
