"""The kernel's Redis client: a full connection pool, what is read from REDIS_URL, and what connecting logs."""

import asyncio
import contextlib
import traceback
from collections.abc import AsyncIterator, Iterator
from typing import Any
from unittest.mock import AsyncMock
from urllib.parse import unquote

import fakeredis
import pytest
import pytest_asyncio
from fakeredis.aioredis import FakeAsyncRedisConnection
from loguru import logger
from redis.asyncio import ConnectionPool, Redis
from redis.exceptions import ConnectionError as RedisConnectionError
from starlette.requests import Request

from app.api import dependencies
from app.config.settings import settings
from app.db import redis as kernel_redis
from app.db.redis_keys import RateLimitKeys

POOL_SIZE = 2


class _InterleavingConnection(FakeAsyncRedisConnection):
    """Lets other tasks run while a reply is on its way, as a network round trip would.

    The in-memory connection answers without yielding, so concurrent commands would
    run one after the other on a single connection and never fill the pool.
    """

    async def read_response(self, **kwargs: Any) -> Any:
        await asyncio.sleep(0)
        return await super().read_response(**kwargs)


@pytest.fixture
def log_lines() -> Iterator[list[str]]:
    """What is logged during the test."""
    lines: list[str] = []
    sink = logger.add(lines.append, format="{message}")
    yield lines
    logger.remove(sink)


@pytest.fixture(params=["url", "host-and-port"])
def _redis_settings(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Configure the connection in either of the two ways init_redis() reads it."""
    monkeypatch.setattr(settings, "REDIS_URL", "redis://localhost:6379/0" if request.param == "url" else None)


@pytest_asyncio.fixture
async def client(
    _redis_settings: None, redis_server: fakeredis.FakeServer, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Redis]:
    """The client init_redis() creates, with a pool of POOL_SIZE connections to the in-memory Redis."""

    def make_connection(pool: ConnectionPool) -> _InterleavingConnection:
        # The in-memory connection does not note when a reply came in, so with a health check
        # interval it would send its PING in the middle of the handshake and mix up the replies.
        return _InterleavingConnection(**pool.connection_kwargs | {"server": redis_server, "health_check_interval": 0})

    monkeypatch.setattr(ConnectionPool, "make_connection", make_connection)
    monkeypatch.setattr(settings, "REDIS_POOL_MAX_SIZE", POOL_SIZE)
    yield await kernel_redis.init_redis()
    await kernel_redis.close_redis()


@contextlib.asynccontextmanager
async def _every_connection_in_use(client: Redis) -> AsyncIterator[None]:
    """Hold all connections of the pool, as commands Redis does not answer would."""
    pool = client.connection_pool
    held = [await pool.get_connection() for _ in range(POOL_SIZE)]
    yield
    for connection in held:
        await pool.release(connection)


@pytest.mark.asyncio
async def test_more_concurrent_commands_than_connections_all_succeed(client: Redis) -> None:
    replies = await asyncio.gather(*(client.ping() for _ in range(POOL_SIZE * 10)), return_exceptions=True)

    assert replies == [True] * (POOL_SIZE * 10)
    # They took turns on the pool's connections; the limit still holds.
    pool = await kernel_redis.get_pool_info()
    assert (pool["current_connections"], pool["in_use_connections"]) == (POOL_SIZE, 0)


@pytest.mark.asyncio
async def test_a_command_gives_up_when_no_connection_comes_free(client: Redis, monkeypatch: pytest.MonkeyPatch) -> None:
    # A Redis that hangs must not pile up requests behind it without end.
    monkeypatch.setattr(client.connection_pool, "timeout", 0.02)

    async with _every_connection_in_use(client):
        with pytest.raises(RedisConnectionError, match="No connection available"):
            await client.ping()

    assert await client.ping() is True


@pytest.mark.asyncio
async def test_the_rate_limiter_keeps_its_own_deadline_while_waiting_for_a_connection(
    client: Redis, monkeypatch: pytest.MonkeyPatch, log_lines: list[str]
) -> None:
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", True)
    monkeypatch.setattr(settings, "RATE_LIMIT_TIMEOUT_MS", 20)
    monkeypatch.setattr(dependencies, "get_redis", lambda: client)
    request = Request({"type": "http", "client": ("203.0.113.7", 4711)})

    async with _every_connection_in_use(client):
        # Far below the pool's own wait: only the limiter's deadline can end this in time.
        async with asyncio.timeout(kernel_redis.POOL_WAIT_TIMEOUT_SECONDS / 2):
            await dependencies.limit_api_requests(request)
    assert any("Rate limiter timed out after 20 ms; request allowed, rule=api" in line for line in log_lines)

    # Giving up while queued costs the pool nothing: the next request is counted again.
    await dependencies.limit_api_requests(request)
    assert await client.get(RateLimitKeys.counter("api", "203.0.113.7")) == b"1"


@pytest.mark.asyncio
async def test_commands_share_what_a_blocking_stream_read_leaves_of_the_pool(client: Redis) -> None:
    # A queue consumer holds one connection for as long as it waits for a message.
    await client.xgroup_create("jobs", "workers", mkstream=True)
    consumer = asyncio.create_task(client.xreadgroup("workers", "worker-1", {"jobs": ">"}, block=0))
    await asyncio.sleep(0)
    assert (await kernel_redis.get_pool_info())["in_use_connections"] == 1

    assert await asyncio.gather(*(client.ping() for _ in range(POOL_SIZE * 10))) == [True] * (POOL_SIZE * 10)
    assert not consumer.done()

    message_id = await client.xadd("jobs", {"kind": "example"})
    assert await consumer == [[b"jobs", [(message_id, {b"kind": b"example"})]]]


@pytest.mark.parametrize(
    "url",
    [
        *(
            pytest.param(f"redis://:{start}{special}{end}@localhost:6379/0", id=f"{name}-{start}")
            for name, special in {
                "slash": "/",
                "hash": "#",
                "question-mark": "?",
                "at-and-slash": "@cache/",
                "not-a-url-character": "\u2100",
            }.items()
            # Digits pass for a port and are connected to; letters make the port invalid.
            for start, end in (("4711", "zq9x"), ("zq9x", "4711"))
        ),
        pytest.param("redis://:4711[zq9x]@localhost:6379/0", id="brackets"),
        pytest.param("unix://app:4711/zq9x@/run/redis.sock", id="unix-socket"),
        pytest.param(":4711zq9x@localhost", id="no-scheme"),
    ],
)
@pytest.mark.asyncio
async def test_a_malformed_url_is_refused_without_quoting_the_password(
    monkeypatch: pytest.MonkeyPatch, log_lines: list[str], url: str
) -> None:
    monkeypatch.setattr(settings, "REDIS_URL", url)

    with pytest.raises(ValueError, match="REDIS_URL is malformed") as refused:
        await kernel_redis.init_redis()

    shown = "".join([*traceback.format_exception(refused.value), *log_lines])
    assert not any(part in shown for part in ("4711", "zq9x", "cache"))


@pytest.mark.parametrize("password", ["p@ss", "p:ss", "p%2Fs%23s%3F"])
def test_the_password_in_the_url_reaches_the_server(monkeypatch: pytest.MonkeyPatch, password: str) -> None:
    monkeypatch.setattr(settings, "REDIS_URL", f"redis://app:{password}@cache.internal:6380/3")

    options = kernel_redis._create_pool().connection_kwargs

    assert options["password"] == unquote(password)
    assert (options["username"], options["host"], options["port"], options["db"]) == ("app", "cache.internal", 6380, 3)


@pytest.mark.parametrize(
    ("url", "address"),
    [
        pytest.param("redis://app:s3cret@cache.internal:6380/3", "cache.internal:6380/3", id="host-and-port"),
        pytest.param("rediss://:s3cret@cache.internal", "cache.internal:6379/0", id="default-port"),
        pytest.param("redis:///2", "localhost:6379/2", id="default-host"),
        pytest.param("unix://app:s3cret@/run/redis.sock?db=1", "/run/redis.sock/1", id="unix-socket"),
        pytest.param(None, "redis.example:6390/0", id="separate-settings"),
    ],
)
@pytest.mark.asyncio
async def test_the_log_names_the_server_connected_to_and_no_credentials(
    monkeypatch: pytest.MonkeyPatch, log_lines: list[str], url: str | None, address: str
) -> None:
    for name, value in {
        "REDIS_URL": url,
        "REDIS_HOST": "redis.example",
        "REDIS_PORT": 6390,
        "REDIS_USERNAME": "app",
        "REDIS_PASSWORD": "s3cret",
    }.items():
        monkeypatch.setattr(settings, name, value)
    ping = AsyncMock(side_effect=[True, RedisConnectionError("Connection refused")])
    monkeypatch.setattr(Redis, "ping", ping)

    await kernel_redis.init_redis()
    await kernel_redis.close_redis()
    with pytest.raises(RedisConnectionError):
        await kernel_redis.init_redis()
    await kernel_redis.close_redis()

    connected, _, failed, _ = log_lines
    assert f"Redis connected: {address} " in connected
    assert f"Redis connection failed: {address}: " in failed
    assert not any("app" in line or "s3cret" in line for line in log_lines)
