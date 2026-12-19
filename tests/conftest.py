"""Fixtures shared by the whole suite."""

import asyncio
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import Any

import fakeredis
import pytest
import time_machine
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.config.settings import Settings, settings
from app.core.security.jwt import get_verification_keys
from app.core.security.token_keys import generate_private_key, private_key_one_line, public_key_pem
from app.core.telemetry import Telemetry
from services.auth.config import settings as auth_settings
from services.auth.security.tokens import get_token_keys


@pytest.fixture(autouse=True, scope="session")
def _token_signing_key() -> Iterator[None]:
    """Sign test tokens with a throwaway in-memory key, which every service verifies with.

    Without it the first token would load whatever the local .env configures,
    or create a key file in the working directory. Its public key is the one
    the other services are configured with (JWT_PUBLIC_KEYS), as in a deployment.
    """
    key = generate_private_key()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(auth_settings, "JWT_PRIVATE_KEY", private_key_one_line(key))
        patch.setattr(auth_settings, "JWT_PRIVATE_KEY_FILE", None)
        patch.setattr(settings, "JWT_PUBLIC_KEYS", [public_key_pem(key.public_key())])
        patch.setattr(settings, "JWT_TRUSTED_PUBLIC_KEYS", [])
        get_token_keys.cache_clear()
        get_verification_keys.cache_clear()
        yield
    get_token_keys.cache_clear()
    get_verification_keys.cache_clear()


@pytest.fixture(autouse=True)
def _rate_limits_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep rate limiting out of tests that are not about it, whatever the local .env says.

    The tests of the limits switch it back on with a limiter of their own.
    """
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)


# ============ Telemetry ============


@pytest.fixture(autouse=True, scope="session")
def telemetry() -> Telemetry:
    """Install the tracer provider the application installs at startup, with export switched off.

    OpenTelemetry accepts its global providers once per process, so this one serves
    the whole session: every test runs as the application does with TELEMETRY_ENABLED=false.
    """
    telemetry = Telemetry(Settings(_env_file=None, TELEMETRY_ENABLED=False, TELEMETRY_SAMPLE_RATIO=1.0))
    telemetry.install()
    return telemetry


@pytest.fixture(scope="session")
def _span_exporter(telemetry: Telemetry) -> InMemorySpanExporter:
    exporter = InMemorySpanExporter()
    telemetry.tracer_provider.add_span_processor(SimpleSpanProcessor(exporter))
    return exporter


@pytest.fixture
def spans(_span_exporter: InMemorySpanExporter) -> Iterator[InMemorySpanExporter]:
    """The spans finished during the test, read with `spans.get_finished_spans()`."""
    _span_exporter.clear()
    yield _span_exporter
    _span_exporter.clear()


# ============ Error bodies ============


@pytest.fixture
def error_body() -> Callable[[int, str, str, str], dict[str, Any]]:
    """Build the body the API answers an error with, from values spelled out by the test.

    `error_body(404, "NOT_FOUND", "USER_NOT_FOUND", "User not found")`: the HTTP
    status code, the canonical status, the reason and the message.
    """

    def build(code: int, status: str, reason: str, message: str) -> dict[str, Any]:
        info = {"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": reason, "domain": "dexter"}
        return {"error": {"code": code, "message": message, "status": status, "details": [info]}}

    return build


# ============ Time and Redis without the real things ============

# When the clock of a test starts. Whole seconds, so rendered timestamps are exact.
CLOCK_START = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


@pytest.fixture
def clock() -> Iterator[time_machine.Traveller]:
    """Stop the clock at CLOCK_START; a test moves it with `clock.shift(...)` instead of sleeping.

    Token expiry, `utc_now()` and the expiry of keys in the in-memory Redis all read this clock.
    """
    with time_machine.travel(CLOCK_START, tick=False) as traveller:
        yield traveller


@pytest.fixture
def redis_server(clock: time_machine.Traveller) -> fakeredis.FakeServer:
    """The in-memory Redis behind `redis`; set `connected = False` on it to simulate an outage."""
    return fakeredis.FakeServer()


@pytest.fixture
def redis(redis_server: fakeredis.FakeServer) -> fakeredis.FakeAsyncRedis:
    """An in-memory Redis that runs the Lua scripts. It returns bytes, like the application's client."""
    return fakeredis.FakeAsyncRedis(server=redis_server)


class InterleavingRedis(fakeredis.FakeAsyncRedis):
    """Lets other tasks run before every command, as a network round trip would.

    The plain in-memory client never yields, so concurrent callers would run one
    after the other and a read-then-write sequence would look atomic. With this
    client they interleave between commands, and only what Redis does in a
    single command or script stays atomic.
    """

    async def execute_command(self, *args: Any, **options: Any) -> Any:
        await asyncio.sleep(0)
        return await super().execute_command(*args, **options)


@pytest.fixture
def interleaving_redis(redis_server: fakeredis.FakeServer) -> InterleavingRedis:
    """An in-memory Redis for tests of concurrent callers."""
    return InterleavingRedis(server=redis_server)
