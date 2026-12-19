"""The example service: a business service built on the kernel, verifying the auth service's tokens."""

import uuid
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any

import fakeredis
import pytest
from fastapi.testclient import TestClient

from app.config.settings import settings
from app.core.security.jwt import TOKEN_TYPE_ACCESS, get_verification_keys
from app.core.security.token_keys import generate_private_key, public_key_pem
from app.http import auth as kernel_auth
from app.http import dependencies, health
from app.http.auth import ACCESS_TOKEN_COOKIE_NAME
from app.http.dependencies import RATE_LIMIT_API
from services.auth.security.tokens import TokenSigner, create_access_token, create_refresh_token
from services.auth.services.sessions import Session, SessionStore
from services.example.main import app

ErrorBody = Callable[[int, str, str, str], dict[str, Any]]

ME = "/api/v1/example/me"


@pytest.fixture
def client(redis: fakeredis.FakeAsyncRedis, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """A client of the example service, on the in-memory Redis the auth service keeps its sessions in."""
    monkeypatch.setattr(kernel_auth, "get_redis", lambda: redis)
    yield TestClient(app, raise_server_exceptions=False)


async def _signed_in(redis: fakeredis.FakeAsyncRedis) -> tuple[uuid.UUID, uuid.UUID, str]:
    """Open a session the way the auth service does and return (user ID, session ID, access token)."""
    user_id, session_id = uuid.uuid7(), uuid.uuid7()
    await SessionStore(redis).create(Session(id=session_id, user_id=user_id, refresh_id="r1"), timedelta(days=1))
    return user_id, session_id, create_access_token(str(user_id), session_id=session_id)


@pytest.mark.asyncio
async def test_a_signed_in_user_is_known_by_id(client: TestClient, redis: fakeredis.FakeAsyncRedis) -> None:
    user_id, _, token = await _signed_in(redis)

    response = client.get(ME, headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200
    assert response.json() == {"user_id": str(user_id), "message": f"Hello, {user_id}"}


@pytest.mark.asyncio
async def test_the_cookie_of_a_browser_session_works_too(client: TestClient, redis: fakeredis.FakeAsyncRedis) -> None:
    user_id, _, token = await _signed_in(redis)
    client.cookies.set(ACCESS_TOKEN_COOKIE_NAME, token)

    assert client.get(ME).json()["user_id"] == str(user_id)


@pytest.mark.asyncio
async def test_logout_in_the_auth_service_takes_effect_here_at_once(
    client: TestClient, redis: fakeredis.FakeAsyncRedis, error_body: ErrorBody
) -> None:
    user_id, session_id, token = await _signed_in(redis)
    await SessionStore(redis).delete(user_id, session_id)

    response = client.get(ME, headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401
    assert response.json() == error_body(
        401, "UNAUTHENTICATED", "UNAUTHENTICATED", "Invalid authentication credentials"
    )


@pytest.mark.asyncio
async def test_a_session_only_vouches_for_its_own_user(client: TestClient, redis: fakeredis.FakeAsyncRedis) -> None:
    _, session_id, _ = await _signed_in(redis)
    token = create_access_token(str(uuid.uuid7()), session_id=session_id)

    assert client.get(ME, headers={"Authorization": f"Bearer {token}"}).status_code == 401


@pytest.mark.parametrize(
    "token",
    [
        pytest.param(lambda: "", id="none"),
        pytest.param(lambda: "not-a-token", id="malformed"),
        pytest.param(
            lambda: create_refresh_token(str(uuid.uuid7()), session_id=uuid.uuid7(), token_id="r1"), id="refresh"
        ),
        pytest.param(lambda: TokenSigner(generate_private_key()).sign({"sub": "x"}), id="unknown-key"),
    ],
)
def test_anything_but_a_valid_access_token_is_refused(client: TestClient, token: Callable[[], str]) -> None:
    value = token()
    headers = {"Authorization": f"Bearer {value}"} if value else {}

    response = client.get(ME, headers=headers)

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


@pytest.fixture
def other_issuer() -> Iterator[TokenSigner]:
    """The signer of another backend whose public key the deployment trusts (JWT_TRUSTED_PUBLIC_KEYS)."""
    signer = TokenSigner(generate_private_key())
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(settings, "JWT_TRUSTED_PUBLIC_KEYS", [public_key_pem(signer.public_key)])
        get_verification_keys.cache_clear()
        yield signer
    get_verification_keys.cache_clear()


def test_a_token_of_another_trusted_issuer_needs_no_session(client: TestClient, other_issuer: TokenSigner) -> None:
    user_id = uuid.uuid7()
    claims = {"iss": settings.JWT_ISSUER, "sub": str(user_id), "exp": 4102444800, "token_type": TOKEN_TYPE_ACCESS}

    response = client.get(ME, headers={"Authorization": f"Bearer {other_issuer.sign(claims)}"})

    assert response.status_code == 200
    assert response.json()["user_id"] == str(user_id)


@pytest.mark.asyncio
async def test_a_session_store_outage_is_a_server_error_not_bad_credentials(
    client: TestClient, redis: fakeredis.FakeAsyncRedis, redis_server: fakeredis.FakeServer
) -> None:
    _, _, token = await _signed_in(redis)
    redis_server.connected = False

    response = client.get(ME, headers={"Authorization": f"Bearer {token}"})

    # A 401 would make the client drop a session that is in fact valid.
    assert response.status_code == 500


def test_the_kernel_gives_every_service_a_health_check(monkeypatch: pytest.MonkeyPatch) -> None:
    async def reachable() -> bool:
        return True

    monkeypatch.setattr(health, "check_db_health", reachable)
    monkeypatch.setattr(health, "check_redis_health", reachable)

    response = TestClient(app).get("/health")

    assert response.json() == {"status": "ok", "checks": {"db": True, "redis": True}}


@pytest.mark.asyncio
async def test_the_service_refuses_to_start_without_keys_to_verify_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "SECRET_KEY", "a" * 64)
    monkeypatch.setattr(settings, "JWT_PUBLIC_KEYS", [])
    monkeypatch.setattr(settings, "JWT_TRUSTED_PUBLIC_KEYS", [])
    get_verification_keys.cache_clear()
    try:
        with pytest.raises(ValueError, match="JWT_PUBLIC_KEYS is required"):
            async with app.router.lifespan_context(app):
                pass
    finally:
        get_verification_keys.cache_clear()


def test_routes_count_against_the_general_rate_limit(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    counted: list[str] = []

    class Limiter:
        async def allow(self, rule: str, client: str, limit: int, window: timedelta) -> tuple[bool, timedelta]:
            counted.append(rule)
            return True, window

    monkeypatch.setattr(dependencies, "get_rate_limiter", Limiter)
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", True)

    client.get(ME)

    assert counted == [RATE_LIMIT_API]
    for path, item in app.openapi()["paths"].items():
        for method, operation in item.items():
            assert ("429" in operation["responses"]) == (path != "/health"), f"{method.upper()} {path}"


def test_websocket_echoes_messages() -> None:
    with TestClient(app).websocket_connect("/api/v1/example/ws") as websocket:
        assert websocket.receive_json()["type"] == "welcome"
        websocket.send_json({"type": "message", "content": "hi"})
        assert websocket.receive_json() == {"type": "echo", "content": "hi"}
