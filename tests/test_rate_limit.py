"""Rate limiting: the fixed-window counter, the dependency that enforces a rule, and where the rules apply."""

import asyncio
from collections import Counter
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any

import fakeredis
import pytest
import time_machine
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from loguru import logger
from pydantic import ValidationError
from redis.exceptions import ConnectionError as RedisConnectionError

from app.config.settings import Settings, settings
from app.core.exceptions import register_exception_handlers
from app.core.rate_limit import RateLimiter
from app.core.request_id import REQUEST_ID_HEADER
from app.db.redis_keys import RateLimitKeys
from app.http import dependencies
from app.http import health as common_routes
from app.http.dependencies import API_PREFIX, RATE_LIMIT_API, limit_api_requests
from services.auth.api.dependencies import (
    RATE_LIMIT_AUTH,
    get_auth_service,
    get_oauth_service,
    get_passkey_service,
    limit_auth_requests,
)
from services.auth.api.mcp import MCP_PATH
from services.auth.config import Settings as AuthSettings
from services.auth.config import settings as auth_settings
from services.auth.main import app
from services.auth.security import JWKS_PATH
from services.auth.services.oauth import OAuthConfig

ErrorBody = Callable[[int, str, str, str], dict[str, Any]]

WINDOW = timedelta(minutes=1)

# The endpoints that hand out tokens: they count against the stricter rule too.
TOKEN_ENDPOINTS = {
    "POST /api/v1/auth/login",
    "POST /api/v1/auth/wallet/nonce",
    "POST /api/v1/auth/wallet/login",
    "POST /api/v1/auth/passkey/options",
    "POST /api/v1/auth/passkey/login",
    "POST /api/v1/auth/refresh",
    # The consent flow is where a person is asked to decide; the token endpoint is not here:
    # programs call it, many users from one address, and it has nothing to guess.
    "GET /oauth/authorize",
    "POST /oauth/authorize",
}

# Outside /api/v1, but counted against the general rule all the same.
SYSTEM_PATHS_UNDER_THE_GENERAL_RULE = {
    MCP_PATH,
    "/oauth/authorize",
    "/oauth/token",
    "/.well-known/oauth-authorization-server",
    "/.well-known/oauth-protected-resource",
    "/.well-known/oauth-protected-resource/mcp",
}


# ============ The counter ============


def test_counter_key_keeps_its_layout() -> None:
    assert RateLimitKeys.counter("auth", "203.0.113.7") == "dexter:ratelimit:auth:203.0.113.7"
    assert RateLimitKeys.counter("api", "2001:db8::1") == "dexter:ratelimit:api:2001:db8::1"


@pytest.mark.asyncio
async def test_limiter_counts_in_a_fixed_window(redis: fakeredis.FakeAsyncRedis, clock: time_machine.Traveller) -> None:
    limiter = RateLimiter(redis)
    limit = 3

    # 1. Up to the limit, requests pass.
    for _ in range(limit):
        allowed, _retry_after = await limiter.allow("auth", "203.0.113.7", limit, WINDOW)
        assert allowed

    # 2. The next one is refused and told when the window ends.
    clock.shift(timedelta(seconds=20))
    allowed, retry_after = await limiter.allow("auth", "203.0.113.7", limit, WINDOW)
    assert not allowed
    assert retry_after == timedelta(seconds=40)

    # 3. Another client has its own counter.
    allowed, _retry_after = await limiter.allow("auth", "203.0.113.8", limit, WINDOW)
    assert allowed

    # 4. A new window starts once the first has ended.
    clock.shift(timedelta(seconds=41))
    allowed, retry_after = await limiter.allow("auth", "203.0.113.7", limit, WINDOW)
    assert allowed
    assert retry_after == WINDOW


@pytest.mark.asyncio
async def test_each_rule_has_counters_of_its_own(redis: fakeredis.FakeAsyncRedis) -> None:
    limiter = RateLimiter(redis)

    assert (await limiter.allow("auth", "203.0.113.7", 1, WINDOW))[0]
    assert not (await limiter.allow("auth", "203.0.113.7", 1, WINDOW))[0]

    # The stricter rule being exhausted does not eat into the general one.
    assert (await limiter.allow("api", "203.0.113.7", 1, WINDOW))[0]


@pytest.mark.asyncio
async def test_window_starts_with_the_first_request_and_is_not_extended(
    redis: fakeredis.FakeAsyncRedis, clock: time_machine.Traveller
) -> None:
    limiter = RateLimiter(redis)
    key = RateLimitKeys.counter("auth", "203.0.113.7")

    await limiter.allow("auth", "203.0.113.7", 3, WINDOW)
    assert await redis.pttl(key) == 60_000

    clock.shift(timedelta(seconds=45))
    await limiter.allow("auth", "203.0.113.7", 3, WINDOW)
    assert await redis.pttl(key) == 15_000, "later requests must not push the end of the window back"


@pytest.mark.asyncio
async def test_limiter_repairs_a_counter_without_expiry(redis: fakeredis.FakeAsyncRedis) -> None:
    # A counter without an expiry would lock a client out for good.
    key = RateLimitKeys.counter("auth", "203.0.113.7")
    await redis.set(key, 99)

    allowed, retry_after = await RateLimiter(redis).allow("auth", "203.0.113.7", 3, WINDOW)

    assert not allowed
    assert retry_after == WINDOW
    assert await redis.pttl(key) == 60_000


@pytest.mark.asyncio
async def test_concurrent_requests_are_each_counted_and_the_counter_always_expires(
    interleaving_redis: fakeredis.FakeAsyncRedis,
) -> None:
    # Concurrent callers interleave between commands; counting and setting the expiry must be one step.
    redis = interleaving_redis
    limiter = RateLimiter(redis)

    results = await asyncio.gather(*(limiter.allow("auth", "203.0.113.7", 3, WINDOW) for _ in range(10)))

    assert sum(allowed for allowed, _retry_after in results) == 3
    assert await redis.get(RateLimitKeys.counter("auth", "203.0.113.7")) == b"10"
    assert await redis.pttl(RateLimitKeys.counter("auth", "203.0.113.7")) == 60_000
    assert {retry_after for _allowed, retry_after in results} == {WINDOW}


# ============ The dependency ============


class FakeRateLimiter:
    """Counts requests per rule and client in memory and never resets."""

    def __init__(self, retry_after: timedelta | None = None, error: Exception | None = None) -> None:
        self.counts: Counter[tuple[str, str]] = Counter()
        self.retry_after = retry_after
        self.error = error

    async def allow(self, rule: str, client: str, limit: int, window: timedelta) -> tuple[bool, timedelta]:
        if self.error is not None:
            raise self.error
        self.counts[rule, client] += 1
        retry_after = window / 2 if self.retry_after is None else self.retry_after
        return self.counts[rule, client] <= limit, retry_after


@pytest.fixture
def limiter(monkeypatch: pytest.MonkeyPatch) -> FakeRateLimiter:
    """Switch rate limiting on with an in-memory limiter: 2 requests per 90 seconds under either rule."""
    fake = FakeRateLimiter()
    monkeypatch.setattr(dependencies, "get_rate_limiter", lambda: fake)
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", True)
    for rule, config in (("AUTH", auth_settings), ("API", settings)):
        monkeypatch.setattr(config, f"RATE_LIMIT_{rule}_REQUESTS", 2)
        monkeypatch.setattr(config, f"RATE_LIMIT_{rule}_WINDOW_SECONDS", 90)
    return fake


def _limited_client(client_ip: str = "203.0.113.7") -> TestClient:
    """A client, seen by the server as `client_ip`, of an app with one route under the auth rule."""
    probe = FastAPI()
    register_exception_handlers(probe)

    @probe.get("/", dependencies=[Depends(limit_auth_requests)])
    async def limited() -> dict[str, bool]:
        return {"ok": True}

    return TestClient(probe, client=(client_ip, 4711))


def test_requests_over_the_limit_are_rejected(limiter: FakeRateLimiter, error_body: ErrorBody) -> None:
    client = _limited_client()

    assert [client.get("/").status_code for _ in range(2)] == [200, 200]
    response = client.get("/")

    assert response.status_code == 429
    assert response.json() == error_body(
        429, "RESOURCE_EXHAUSTED", "RATE_LIMIT_EXCEEDED", "Too many requests, retry later"
    )
    # The seconds left in the window.
    assert response.headers["Retry-After"] == "45"

    # The limit is per client: another address is not affected.
    assert _limited_client("203.0.113.8").get("/").status_code == 200
    assert limiter.counts == {("auth", "203.0.113.7"): 3, ("auth", "203.0.113.8"): 1}


@pytest.mark.parametrize(
    ("retry_after", "expected"),
    [
        # A client told to wait 0 seconds retries at once.
        pytest.param(timedelta(milliseconds=50), "1", id="at-least-one-second"),
        pytest.param(timedelta(0), "1", id="window-just-ended"),
        pytest.param(timedelta(seconds=44, milliseconds=200), "45", id="rounded-up"),
    ],
)
def test_retry_after_is_whole_seconds_and_at_least_one(
    limiter: FakeRateLimiter, monkeypatch: pytest.MonkeyPatch, retry_after: timedelta, expected: str
) -> None:
    monkeypatch.setattr(auth_settings, "RATE_LIMIT_AUTH_REQUESTS", 1)
    limiter.retry_after = retry_after
    client = _limited_client()
    client.get("/")

    response = client.get("/")

    assert response.status_code == 429
    assert response.headers["Retry-After"] == expected


def test_limiter_failure_lets_the_request_through_and_is_logged(limiter: FakeRateLimiter) -> None:
    # An unreachable limiter must not turn into an outage of the API.
    limiter.error = RedisConnectionError("Connection refused")
    warnings: list[str] = []
    sink = logger.add(warnings.append, level="WARNING")
    try:
        statuses = [_limited_client().get("/").status_code for _ in range(5)]
    finally:
        logger.remove(sink)

    assert statuses == [200] * 5
    assert len(warnings) == 5
    assert "Rate limiter unavailable" in warnings[0]
    assert "rule=auth" in warnings[0]


def test_hanging_limiter_lets_the_request_through_after_the_timeout(
    limiter: FakeRateLimiter, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A Redis that accepts the connection and never answers must not hold every
    # request for its socket timeout.
    async def hang(*_args: Any) -> tuple[bool, timedelta]:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    monkeypatch.setattr(limiter, "allow", hang)
    monkeypatch.setattr(settings, "RATE_LIMIT_TIMEOUT_MS", 20)
    warnings: list[str] = []
    sink = logger.add(warnings.append, level="WARNING")
    try:
        statuses = [_limited_client().get("/").status_code for _ in range(2)]
    finally:
        logger.remove(sink)

    assert statuses == [200, 200]
    assert len(warnings) == 2
    assert "Rate limiter timed out after 20 ms; request allowed, rule=auth" in warnings[0]


def test_requests_pass_when_redis_was_never_initialized(monkeypatch: pytest.MonkeyPatch) -> None:
    # The real limiter, with Redis in the state it has before startup (and in most tests).
    def not_initialized() -> None:
        raise RuntimeError("Redis not initialized; call init_redis() first")

    monkeypatch.setattr(dependencies, "get_redis", not_initialized)
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", True)
    monkeypatch.setattr(auth_settings, "RATE_LIMIT_AUTH_REQUESTS", 1)

    assert [_limited_client().get("/").status_code for _ in range(3)] == [200, 200, 200]


@pytest.mark.parametrize(
    ("name", "value"),
    [
        pytest.param("RATE_LIMIT_ENABLED", False, id="switched-off"),
        pytest.param("RATE_LIMIT_AUTH_REQUESTS", 0, id="zero-requests"),
        pytest.param("RATE_LIMIT_AUTH_WINDOW_SECONDS", 0, id="zero-window"),
    ],
)
def test_disabled_rule_never_consults_the_limiter(
    limiter: FakeRateLimiter, monkeypatch: pytest.MonkeyPatch, name: str, value: Any
) -> None:
    monkeypatch.setattr(settings if name in Settings.model_fields else auth_settings, name, value)
    client = _limited_client()

    assert [client.get("/").status_code for _ in range(5)] == [200] * 5
    assert limiter.counts == {}


def test_each_rule_reads_its_own_settings(limiter: FakeRateLimiter, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(auth_settings, "RATE_LIMIT_AUTH_REQUESTS", 1)
    monkeypatch.setattr(settings, "RATE_LIMIT_API_REQUESTS", 3)
    probe = FastAPI()
    register_exception_handlers(probe)

    @probe.get("/auth", dependencies=[Depends(limit_auth_requests)])
    @probe.get("/api", dependencies=[Depends(limit_api_requests)])
    async def limited() -> dict[str, bool]:
        return {"ok": True}

    client = TestClient(probe)

    assert [client.get("/auth").status_code for _ in range(2)] == [200, 429]
    assert [client.get("/api").status_code for _ in range(4)] == [200, 200, 200, 429]


# ============ Where the rules apply ============


class _StubAuthService:
    """Stands in for AuthService: building the real one opens a database session."""

    async def logout(self, access_token: str | None, refresh_token: str | None) -> None:
        return None


class _StubOAuthService:
    """Stands in for OAuthService: only where the authorization server lives is needed here."""

    config = OAuthConfig(
        issuer="http://testserver", login_url="http://testserver/login", client_metadata_documents=False, clients={}
    )


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    # No `with` block, so the lifespan (database / Redis startup) is not run.
    async def reachable() -> bool:
        return True

    monkeypatch.setattr(common_routes, "check_db_health", reachable)
    monkeypatch.setattr(common_routes, "check_redis_health", reachable)
    # Both services are replaced: building the real ones opens a database session.
    app.dependency_overrides[get_auth_service] = _StubAuthService
    app.dependency_overrides[get_passkey_service] = object
    app.dependency_overrides[get_oauth_service] = _StubOAuthService
    try:
        yield TestClient(app, raise_server_exceptions=False, follow_redirects=False)
    finally:
        app.dependency_overrides.pop(get_auth_service)
        app.dependency_overrides.pop(get_passkey_service)
        app.dependency_overrides.pop(get_oauth_service)


def _is_under_the_general_rule(path: str) -> bool:
    """Every route under /api/v1, and the MCP endpoint with its OAuth endpoints, which sit outside the prefix."""
    return path.startswith(API_PREFIX + "/") or path in SYSTEM_PATHS_UNDER_THE_GENERAL_RULE


def _operations() -> list[tuple[str, str]]:
    """Every documented (method, path) of the application."""
    return [
        (method.upper(), path)
        for path, item in app.openapi()["paths"].items()
        for method in item
        if method in ("get", "post", "put", "patch", "delete")
    ]


def _call(client: TestClient, method: str, path: str) -> int:
    url = path.replace("{api_key_id}", "0198f2b5-10aa-7c55-b0d3-4e6f8a1c2d33")
    url = url.replace("{passkey_id}", "0198f2b5-10aa-7c55-b0d3-4e6f8a1c2d34")
    assert "{" not in url, f"give {path} a path parameter value"
    return client.request(method, url, json={}).status_code


def test_each_rule_keeps_its_own_count(client: TestClient, limiter: FakeRateLimiter) -> None:
    # A sign-in endpoint counts against both rules, any other API route against
    # the general one only, and a system endpoint against neither.
    client.post("/api/v1/auth/wallet/nonce", json={})
    client.get("/api/v1/auth/me")
    client.get("/health")

    assert limiter.counts == {(RATE_LIMIT_API, "testclient"): 2, (RATE_LIMIT_AUTH, "testclient"): 1}


def test_every_api_route_is_limited_and_only_token_endpoints_get_the_stricter_rule(
    client: TestClient, limiter: FakeRateLimiter, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "RATE_LIMIT_API_REQUESTS", 1000)
    monkeypatch.setattr(auth_settings, "RATE_LIMIT_AUTH_REQUESTS", 1000)
    operations = _operations()
    assert {f"{method} {path}" for method, path in operations} >= TOKEN_ENDPOINTS

    for method, path in operations:
        limiter.counts.clear()

        status = _call(client, method, path)

        expected = Counter()
        if _is_under_the_general_rule(path):
            expected[RATE_LIMIT_API, "testclient"] = 1
        if f"{method} {path}" in TOKEN_ENDPOINTS:
            expected[RATE_LIMIT_AUTH, "testclient"] = 1
        assert limiter.counts == expected, f"{method} {path} (answered {status})"


def test_system_paths_are_not_limited(client: TestClient, limiter: FakeRateLimiter) -> None:
    for _ in range(5):
        assert client.get("/health").status_code == 200
        assert client.get(JWKS_PATH).status_code == 200

    assert limiter.counts == {}


def test_refused_request_gets_the_shared_error_body(
    client: TestClient, limiter: FakeRateLimiter, error_body: ErrorBody
) -> None:
    for _ in range(2):
        client.post("/api/v1/auth/wallet/login", json={})

    response = client.post("/api/v1/auth/wallet/login", json={})

    assert response.status_code == 429
    assert response.json() == error_body(
        429, "RESOURCE_EXHAUSTED", "RATE_LIMIT_EXCEEDED", "Too many requests, retry later"
    )
    assert response.headers["Retry-After"] == "45"
    assert response.headers[REQUEST_ID_HEADER]


def test_general_rule_is_checked_first_and_a_refusal_stops_there(
    client: TestClient, limiter: FakeRateLimiter, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "RATE_LIMIT_API_REQUESTS", 1)
    monkeypatch.setattr(auth_settings, "RATE_LIMIT_AUTH_REQUESTS", 5)
    client.get("/api/v1/info")

    response = client.post("/api/v1/auth/refresh")

    assert response.status_code == 429
    # Refused by the general rule, so the request never counted against the stricter one.
    assert limiter.counts == {(RATE_LIMIT_API, "testclient"): 2}


def test_requests_that_reach_no_route_are_not_counted(client: TestClient, limiter: FakeRateLimiter) -> None:
    unknown = client.get("/api/v1/does-not-exist")
    wrong_method = client.get("/api/v1/auth/login")
    cross_origin = client.post(
        "/api/v1/auth/login", json={}, headers={"Sec-Fetch-Site": "cross-site", "Origin": "https://evil.example.net"}
    )

    assert (unknown.status_code, wrong_method.status_code, cross_origin.status_code) == (404, 405, 403)
    assert limiter.counts == {}


def test_no_route_consults_the_limiter_when_rate_limiting_is_off(
    client: TestClient, limiter: FakeRateLimiter, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)

    for _ in range(5):
        assert client.post("/api/v1/auth/wallet/nonce", json={}).status_code == 400

    assert limiter.counts == {}


def test_openapi_documents_the_429_of_every_api_route() -> None:
    for path, item in app.openapi()["paths"].items():
        for method, operation in item.items():
            documented = "429" in operation["responses"]
            assert documented == _is_under_the_general_rule(path), f"{method.upper()} {path}"


# ============ Settings ============


def test_rate_limit_defaults_match_the_go_backend() -> None:
    # The general rule is the kernel's, the stricter one of the token endpoints the auth service's.
    fields = Settings.model_fields | AuthSettings.model_fields
    defaults = {name: field.default for name, field in fields.items() if name.startswith("RATE_LIMIT_")}

    assert defaults == {
        "RATE_LIMIT_ENABLED": True,
        "RATE_LIMIT_TIMEOUT_MS": 200,
        "RATE_LIMIT_AUTH_REQUESTS": 20,
        "RATE_LIMIT_AUTH_WINDOW_SECONDS": 60,
        "RATE_LIMIT_API_REQUESTS": 600,
        "RATE_LIMIT_API_WINDOW_SECONDS": 60,
    }


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("RATE_LIMIT_AUTH_REQUESTS", -1),
        ("RATE_LIMIT_API_REQUESTS", -1),
        ("RATE_LIMIT_AUTH_WINDOW_SECONDS", 0),
        ("RATE_LIMIT_API_WINDOW_SECONDS", 0),
        ("RATE_LIMIT_TIMEOUT_MS", 0),
    ],
)
def test_nonsensical_rate_limit_settings_stop_the_startup(name: str, value: int) -> None:
    config = Settings if name in Settings.model_fields else AuthSettings
    with pytest.raises(ValidationError, match=name):
        config(_env_file=None, **{name: value})


def test_zero_requests_is_accepted_as_no_limit() -> None:
    assert AuthSettings(_env_file=None, RATE_LIMIT_AUTH_REQUESTS=0).RATE_LIMIT_AUTH_REQUESTS == 0
    assert Settings(_env_file=None, RATE_LIMIT_API_REQUESTS=0).RATE_LIMIT_API_REQUESTS == 0
