"""Tokens over HTTP: who a token identifies, how it is refreshed and revoked, and the public key endpoint."""

import base64
import uuid
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any

import fakeredis
import jwt
import pytest
import time_machine
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import FastAPI
from fastapi import Response as FastAPIResponse
from fastapi.testclient import TestClient
from httpx2 import Response

from app.config.settings import settings
from app.core.exceptions import register_exception_handlers
from services.auth.api.common import jwks_router
from services.auth.api.dependencies import CurrentUser, get_auth_service
from services.auth.api.routes.auth import login, wallet
from services.auth.config import settings as auth_settings
from services.auth.models.user import User
from services.auth.security import (
    ACCESS_TOKEN_COOKIE_NAME,
    JWKS_PATH,
    REFRESH_TOKEN_COOKIE_NAME,
    TOKEN_TYPE_ACCESS,
    clear_auth_cookies,
    create_access_token,
    create_refresh_token,
    get_token_keys,
    set_access_token_cookie,
    set_refresh_token_cookie,
)
from services.auth.security.tokens import TokenSigner
from services.auth.security.wallet import sign_in_nonce
from services.auth.services import AuthService
from services.auth.services.sessions import REFRESH_REUSE_GRACE

from .helpers import (
    ACCESS_TOKEN_MINUTES,
    PASSWORD,
    FakeUserRepository,
    build_service,
    claims_of,
    foreign_token,
    new_wallet,
    password_user,
    sign_message,
)

ALICE = password_user("alice")
BOB = password_user("bob")

ERROR_INFO_TYPE = "type.googleapis.com/google.rpc.ErrorInfo"


def _error(code: int, status: str, reason: str, message: str) -> dict[str, Any]:
    """The body the API answers an error with."""
    info = {"@type": ERROR_INFO_TYPE, "reason": reason, "domain": "dexter"}
    return {"error": {"code": code, "message": message, "status": status, "details": [info]}}


INTERNAL_ERROR = _error(500, "INTERNAL", "INTERNAL_ERROR", "Internal server error")

# Builds a token to present, given the tokens of ALICE's live session.
TokenFactory = Callable[[dict[str, str]], str]


@pytest.fixture
def users() -> FakeUserRepository:
    return FakeUserRepository(ALICE, BOB)


@pytest.fixture
def client(redis: fakeredis.FakeAsyncRedis, users: FakeUserRepository) -> Iterator[TestClient]:
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(login.router, prefix="/api/v1/auth")
    app.include_router(wallet.router, prefix="/api/v1/auth")
    app.include_router(jwks_router)

    @app.get("/whoami")
    async def whoami(current_user: CurrentUser) -> dict[str, str]:
        return {"id": str(current_user.id)}

    app.dependency_overrides[get_auth_service] = lambda: build_service(redis, users)
    # One event loop for the whole test, so the in-memory Redis is used from a single loop.
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _cookies(*, access: str | None = None, refresh: str | None = None) -> dict[str, str]:
    """A Cookie header presenting exactly these tokens."""
    pairs = {ACCESS_TOKEN_COOKIE_NAME: access, REFRESH_TOKEN_COOKIE_NAME: refresh}
    return {"Cookie": "; ".join(f"{name}={value}" for name, value in pairs.items() if value is not None)}


def _tokens(response: Response) -> dict[str, str]:
    """The tokens a response set as cookies."""
    return {
        "access": response.cookies.get(ACCESS_TOKEN_COOKIE_NAME),
        "refresh": response.cookies.get(REFRESH_TOKEN_COOKIE_NAME),
    }


def _login(client: TestClient, user: User = ALICE) -> dict[str, str]:
    """Log a user in over HTTP and return the tokens of the new session.

    The client's cookie jar is emptied, so each test presents tokens explicitly.
    """
    response = client.post("/api/v1/auth/login", json={"username": user.username, "password": PASSWORD})
    assert response.status_code == 200, response.text
    tokens = _tokens(response)
    client.cookies.clear()
    return tokens


def _session_id(tokens: dict[str, str]) -> uuid.UUID:
    return uuid.UUID(claims_of(tokens["access"])["sid"])


def _cleared_cookies(response: Response) -> set[str]:
    """Names of the cookies a response tells the browser to drop."""
    cleared = set()
    for header in response.headers.get_list("set-cookie"):
        name, _, rest = header.partition("=")
        if rest.startswith('"";') and "Max-Age=0" in rest:
            cleared.add(name)
    return cleared


def _is_logged_in(client: TestClient, tokens: dict[str, str]) -> bool:
    status = client.get("/whoami", headers=_bearer(tokens["access"])).status_code
    assert status in (200, 401)
    return status == 200


AUTH_COOKIES = {ACCESS_TOKEN_COOKIE_NAME, REFRESH_TOKEN_COOKIE_NAME}


# ============ Who a token identifies ============


def test_login_starts_a_session_and_sets_both_cookies(client: TestClient) -> None:
    response = client.post("/api/v1/auth/login", json={"username": ALICE.username, "password": PASSWORD})

    assert response.status_code == 200
    assert response.json() == {"token_type": "bearer", "expires_in": ACCESS_TOKEN_MINUTES * 60}
    access, refresh = claims_of(_tokens(response)["access"]), claims_of(_tokens(response)["refresh"])
    assert access["sid"] == refresh["sid"]
    assert refresh["jti"]


def test_access_token_identifies_the_user_by_id(client: TestClient) -> None:
    tokens = _login(client)

    response = client.get("/whoami", headers=_bearer(tokens["access"]))

    assert response.status_code == 200
    assert response.json() == {"id": str(ALICE.id)}


def test_access_token_cookie_is_accepted(client: TestClient) -> None:
    tokens = _login(client)

    response = client.get("/whoami", headers=_cookies(access=tokens["access"]))

    assert response.status_code == 200


@pytest.mark.parametrize(
    "token",
    [
        pytest.param(
            lambda tokens: create_access_token(str(uuid.uuid7()), session_id=_session_id(tokens)), id="unknown-user"
        ),
        # A username is not an identity any more: the subject is the user ID.
        pytest.param(
            lambda tokens: create_access_token(ALICE.username, session_id=_session_id(tokens)),
            id="username-as-subject",
        ),
        pytest.param(lambda tokens: tokens["refresh"], id="refresh-token-as-access-token"),
        pytest.param(lambda tokens: "not-a-token", id="garbage"),
        # Signed by this service but naming no live session: such a token cannot be revoked, so it is refused.
        pytest.param(lambda tokens: create_access_token(str(ALICE.id)), id="token-without-a-session"),
        pytest.param(
            lambda tokens: create_access_token(str(ALICE.id), session_id=uuid.uuid7()),
            id="token-of-an-unknown-session",
        ),
        pytest.param(
            lambda tokens: create_access_token(str(BOB.id), session_id=_session_id(tokens)),
            id="session-of-another-user",
        ),
    ],
)
def test_access_is_refused(client: TestClient, token: TokenFactory) -> None:
    tokens = _login(client)

    response = client.get("/whoami", headers=_bearer(token(tokens)))

    assert response.status_code == 401
    assert response.json() == _error(401, "UNAUTHENTICATED", "UNAUTHENTICATED", "Invalid authentication credentials")


def test_disabled_user_is_refused_although_the_session_is_alive(client: TestClient, users: FakeUserRepository) -> None:
    carol = password_user("carol")
    users.users[carol.id] = carol
    tokens = _login(client, carol)
    carol.is_active = False

    response = client.get("/whoami", headers=_bearer(tokens["access"]))

    assert response.status_code == 403
    assert response.json() == _error(403, "PERMISSION_DENIED", "USER_INACTIVE", "User is inactive")


def test_issued_tokens_carry_the_user_id_as_subject(client: TestClient) -> None:
    tokens = _login(client)

    for token in tokens.values():
        payload = claims_of(token)
        assert payload["sub"] == str(ALICE.id)
        assert payload["iss"] == settings.JWT_ISSUER


def test_token_of_a_trusted_key_is_accepted_without_a_session(trusted_signer: TokenSigner, client: TestClient) -> None:
    # Cross-backend single sign-on: the token was issued by another backend whose
    # public key is in JWT_TRUSTED_PUBLIC_KEYS. Its session lives there, not here.
    token = foreign_token(trusted_signer, ALICE.id, TOKEN_TYPE_ACCESS, sid=str(uuid.uuid7()))

    response = client.get("/whoami", headers=_bearer(token))

    assert response.status_code == 200
    assert response.json() == {"id": str(ALICE.id)}


def test_session_store_outage_is_a_server_error_not_a_rejection(
    client: TestClient, redis_server: fakeredis.FakeServer
) -> None:
    # A 401 would make the client drop a session that is in fact valid.
    tokens = _login(client)
    redis_server.connected = False

    response = client.get("/whoami", headers=_bearer(tokens["access"]))
    refresh = client.post("/api/v1/auth/refresh", headers=_cookies(refresh=tokens["refresh"]))

    assert response.status_code == 500
    assert response.json() == INTERNAL_ERROR
    assert refresh.status_code == 500

    redis_server.connected = True
    assert _is_logged_in(client, tokens)


# ============ Refresh ============


def test_refresh_issues_new_tokens_of_the_same_session(client: TestClient) -> None:
    tokens = _login(client)

    response = client.post("/api/v1/auth/refresh", headers=_cookies(refresh=tokens["refresh"]))

    assert response.status_code == 200
    assert response.json() == {"token_type": "bearer", "expires_in": ACCESS_TOKEN_MINUTES * 60}
    issued = _tokens(response)
    assert client.get("/whoami", headers=_bearer(issued["access"])).json() == {"id": str(ALICE.id)}
    assert claims_of(issued["refresh"])["sid"] == claims_of(tokens["refresh"])["sid"]
    assert claims_of(issued["refresh"])["jti"] != claims_of(tokens["refresh"])["jti"]


def test_refresh_token_works_once(client: TestClient, clock: time_machine.Traveller) -> None:
    tokens = _login(client)
    rotated = _tokens(client.post("/api/v1/auth/refresh", headers=_cookies(refresh=tokens["refresh"])))

    # Past the grace period the replaced token coming back means it was copied.
    clock.shift(REFRESH_REUSE_GRACE + timedelta(seconds=1))
    replay = client.post("/api/v1/auth/refresh", headers=_cookies(refresh=tokens["refresh"]))

    assert replay.status_code == 401
    assert replay.json() == _error(401, "UNAUTHENTICATED", "INVALID_TOKEN", "Invalid refresh token")
    # The session is over for everyone holding its tokens, the rightful holder included.
    assert not _is_logged_in(client, rotated)
    assert client.post("/api/v1/auth/refresh", headers=_cookies(refresh=rotated["refresh"])).status_code == 401


def test_replaced_refresh_token_is_tolerated_within_the_grace_period(
    client: TestClient, clock: time_machine.Traveller
) -> None:
    # Two tabs refreshing at the same moment both hold the old token.
    tokens = _login(client)
    first = _tokens(client.post("/api/v1/auth/refresh", headers=_cookies(refresh=tokens["refresh"])))

    clock.shift(REFRESH_REUSE_GRACE - timedelta(seconds=1))
    second = client.post("/api/v1/auth/refresh", headers=_cookies(refresh=tokens["refresh"]))

    assert second.status_code == 200
    assert claims_of(_tokens(second)["refresh"])["jti"] == claims_of(first["refresh"])["jti"]
    assert _is_logged_in(client, _tokens(second))


@pytest.mark.parametrize(
    "token",
    [
        pytest.param(lambda tokens: tokens["access"], id="access-token-as-refresh-token"),
        pytest.param(
            lambda tokens: create_refresh_token(
                str(uuid.uuid7()), session_id=_session_id(tokens), token_id=claims_of(tokens["refresh"])["jti"]
            ),
            id="unknown-user",
        ),
        pytest.param(
            lambda tokens: create_refresh_token(
                ALICE.username, session_id=_session_id(tokens), token_id=claims_of(tokens["refresh"])["jti"]
            ),
            id="username-as-subject",
        ),
        # A refresh token as this backend issued them before sessions existed.
        pytest.param(lambda tokens: create_refresh_token(str(ALICE.id)), id="token-without-a-session"),
        pytest.param(
            lambda tokens: create_refresh_token(str(ALICE.id), session_id=uuid.uuid7(), token_id=str(uuid.uuid7())),
            id="session-that-does-not-exist",
        ),
        pytest.param(lambda tokens: "not-a-token", id="garbage"),
    ],
)
def test_refresh_is_refused(client: TestClient, token: TokenFactory) -> None:
    tokens = _login(client)

    response = client.post("/api/v1/auth/refresh", headers=_cookies(refresh=token(tokens)))

    assert response.status_code == 401
    assert response.json()["error"]["message"] == "Invalid refresh token"
    assert AUTH_COOKIES.isdisjoint(response.cookies)


def test_refresh_without_a_cookie_is_refused(client: TestClient) -> None:
    tokens = _login(client)

    # The refresh token is only read from its cookie, never from the Authorization header.
    response = client.post("/api/v1/auth/refresh", headers=_bearer(tokens["refresh"]))

    assert response.status_code == 401


# ============ Logout ============


@pytest.mark.parametrize(
    "present",
    [
        pytest.param(lambda tokens: _cookies(access=tokens["access"], refresh=tokens["refresh"]), id="both-cookies"),
        pytest.param(lambda tokens: _cookies(refresh=tokens["refresh"]), id="refresh-cookie-only"),
        pytest.param(lambda tokens: _cookies(access=tokens["access"]), id="access-cookie-only"),
        pytest.param(lambda tokens: _bearer(tokens["access"]), id="bearer-header"),
    ],
)
def test_logout_ends_the_session(client: TestClient, present: Callable[[dict[str, str]], dict[str, str]]) -> None:
    # Regression test: logout used to only clear the cookies, so a copied token kept
    # working until it expired.
    tokens = _login(client)
    other_device = _login(client)

    response = client.post("/api/v1/auth/logout", headers=present(tokens))

    assert response.status_code == 204
    assert response.content == b""
    assert _cleared_cookies(response) == AUTH_COOKIES
    assert not _is_logged_in(client, tokens)
    assert client.post("/api/v1/auth/refresh", headers=_cookies(refresh=tokens["refresh"])).status_code == 401
    assert _is_logged_in(client, other_device)


def test_logout_prefers_the_access_cookie_over_the_header(client: TestClient) -> None:
    in_cookie, in_header = _login(client), _login(client)

    headers = _cookies(access=in_cookie["access"]) | _bearer(in_header["access"])
    response = client.post("/api/v1/auth/logout", headers=headers)

    assert response.status_code == 204
    assert not _is_logged_in(client, in_cookie)
    assert _is_logged_in(client, in_header)


@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({}, id="no-tokens-at-all"),
        pytest.param(_cookies(access="not-a-token", refresh="not-a-token"), id="garbage"),
        pytest.param(_bearer("not-a-token"), id="garbage-in-the-header"),
    ],
)
def test_logout_needs_no_valid_token(client: TestClient, headers: dict[str, str]) -> None:
    tokens = _login(client)

    response = client.post("/api/v1/auth/logout", headers=headers)

    assert response.status_code == 204
    assert _cleared_cookies(response) == AUTH_COOKIES
    # Tokens that name no session are ignored: nobody else is logged out.
    assert _is_logged_in(client, tokens)


def test_logout_works_after_the_access_token_expired(client: TestClient, clock: time_machine.Traveller) -> None:
    # A client whose access token expired can still log out, and that still ends the session.
    tokens = _login(client)
    clock.shift(timedelta(minutes=ACCESS_TOKEN_MINUTES + 1))

    response = client.post("/api/v1/auth/logout", headers=_cookies(access=tokens["access"], refresh=tokens["refresh"]))

    assert response.status_code == 204
    assert _cleared_cookies(response) == AUTH_COOKIES
    assert client.post("/api/v1/auth/refresh", headers=_cookies(refresh=tokens["refresh"])).status_code == 401


def test_logout_that_cannot_end_the_session_fails_but_still_clears_the_cookies(
    client: TestClient, redis_server: fakeredis.FakeServer
) -> None:
    # A failure to end the session must not be reported as a successful logout,
    # but the browser still has to drop its cookies.
    tokens = _login(client)
    redis_server.connected = False

    response = client.post("/api/v1/auth/logout", headers=_cookies(access=tokens["access"], refresh=tokens["refresh"]))

    assert response.status_code == 500
    assert response.json() == INTERNAL_ERROR
    assert _cleared_cookies(response) == AUTH_COOKIES


def test_clearing_the_cookies_names_the_domain_they_were_set_for(monkeypatch: pytest.MonkeyPatch) -> None:
    # Regression test: the deletion left the domain out, and a browser only drops a
    # cookie when the deletion names the domain and path it was set with.
    monkeypatch.setattr(auth_settings, "COOKIE_DOMAIN", ".example.com")
    monkeypatch.setattr(auth_settings, "COOKIE_SECURE", True)
    issued, cleared = FastAPIResponse(), FastAPIResponse()

    set_access_token_cookie(issued, "token")
    set_refresh_token_cookie(issued, "token")
    clear_auth_cookies(cleared)

    def attributes(header: str) -> set[str]:
        kept = ("domain=", "path=", "secure", "httponly", "samesite=")
        return {part.strip().lower() for part in header.split(";") if part.strip().lower().startswith(kept)}

    deletions = cleared.headers.getlist("set-cookie")
    assert [header.split("=")[0] for header in deletions] == [ACCESS_TOKEN_COOKIE_NAME, REFRESH_TOKEN_COOKIE_NAME]
    for deletion, original in zip(deletions, issued.headers.getlist("set-cookie"), strict=True):
        assert "Max-Age=0" in deletion
        assert "domain=.example.com" in attributes(deletion)
        assert attributes(deletion) == attributes(original)


# ============ Logout everywhere ============


def test_logout_all_ends_every_session_of_the_current_user(client: TestClient) -> None:
    first, second = _login(client), _login(client)
    bobs = _login(client, BOB)

    response = client.post("/api/v1/auth/logout-all", headers=_bearer(first["access"]))

    assert response.status_code == 204
    assert response.content == b""
    assert _cleared_cookies(response) == AUTH_COOKIES
    assert not _is_logged_in(client, first)
    assert not _is_logged_in(client, second)
    assert client.post("/api/v1/auth/refresh", headers=_cookies(refresh=second["refresh"])).status_code == 401
    assert _is_logged_in(client, bobs)


@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({}, id="no-token"),
        pytest.param(_bearer("not-a-token"), id="garbage"),
    ],
)
def test_logout_all_requires_login(client: TestClient, headers: dict[str, str]) -> None:
    tokens = _login(client)

    response = client.post("/api/v1/auth/logout-all", headers=headers)

    assert response.status_code == 401
    assert _is_logged_in(client, tokens)


def test_logout_all_does_not_accept_a_refresh_token(client: TestClient) -> None:
    tokens = _login(client)

    response = client.post("/api/v1/auth/logout-all", headers=_cookies(refresh=tokens["refresh"]))

    assert response.status_code == 401
    assert _is_logged_in(client, tokens)


def test_logout_all_that_fails_keeps_the_cookies(
    client: TestClient, redis: fakeredis.FakeAsyncRedis, users: FakeUserRepository
) -> None:
    tokens = _login(client)

    async def unreachable(user_id: uuid.UUID) -> None:
        raise ConnectionError("redis: connection refused")

    def service_that_cannot_revoke() -> AuthService:
        service = build_service(redis, users)
        service.revoke_sessions = unreachable
        return service

    client.app.dependency_overrides[get_auth_service] = service_that_cannot_revoke
    response = client.post("/api/v1/auth/logout-all", headers=_bearer(tokens["access"]))

    assert response.status_code == 500
    assert response.json() == INTERNAL_ERROR
    # Nothing was revoked, so this session is still the user's way back in.
    assert _cleared_cookies(response) == set()
    assert _is_logged_in(client, tokens)


# ============ Wallet login ============


def test_wallet_login_flow(client: TestClient) -> None:
    account = new_wallet()

    issued = client.post("/api/v1/auth/wallet/nonce", json={"wallet_address": account.address.lower()})

    assert issued.status_code == 200
    assert set(issued.json()) == {"nonce", "message"}
    message = issued.json()["message"]
    assert sign_in_nonce(message) == issued.json()["nonce"]
    assert message.startswith(f"app.example.com wants you to sign in with your Ethereum account:\n{account.address}\n")

    response = client.post(
        "/api/v1/auth/wallet/login",
        json={"wallet_address": account.address, "signature": sign_message(account, message), "message": message},
    )

    assert response.status_code == 200
    assert set(response.json()) == {"user_id", "wallet_address"}
    assert response.json()["wallet_address"] == account.address.lower()
    assert client.get("/whoami", headers=_bearer(_tokens(response)["access"])).json() == {
        "id": response.json()["user_id"]
    }


@pytest.mark.parametrize(
    ("attempt", "message"),
    [
        pytest.param(
            lambda account, message: (message, "0x" + "00" * 65),
            "Signature does not match the wallet",
            id="signature-does-not-match",
        ),
        pytest.param(
            lambda account, message: (message + " ", sign_message(account, message + " ")),
            "Sign-in message is not the one issued to this wallet",
            id="not-the-issued-message",
        ),
        pytest.param(
            lambda account, message: (
                "Sign this message to login: abc",
                sign_message(account, "Sign this message to login: abc"),
            ),
            "Sign-in message is not the one issued to this wallet",
            id="legacy-free-form-message",
        ),
        pytest.param(
            lambda account, message: (
                message.replace(sign_in_nonce(message), "f" * 64),
                sign_message(account, message.replace(sign_in_nonce(message), "f" * 64)),
            ),
            "Sign-in message expired or already used; request a new one",
            id="nonce-never-issued",
        ),
    ],
)
def test_refused_wallet_login_is_a_401_saying_which_check_failed(
    client: TestClient, users: FakeUserRepository, attempt: Callable, message: str
) -> None:
    account = new_wallet()
    issued = client.post("/api/v1/auth/wallet/nonce", json={"wallet_address": account.address}).json()["message"]
    sent, signature = attempt(account, issued)

    response = client.post(
        "/api/v1/auth/wallet/login",
        json={"wallet_address": account.address, "signature": signature, "message": sent},
    )

    assert response.status_code == 401
    assert response.json() == _error(401, "UNAUTHENTICATED", "INVALID_CREDENTIALS", message)
    assert AUTH_COOKIES.isdisjoint(response.cookies)
    assert len(users.users) == 2, "a refused login registered the wallet"


def test_wallet_login_message_works_once_over_http(client: TestClient) -> None:
    account = new_wallet()
    message = client.post("/api/v1/auth/wallet/nonce", json={"wallet_address": account.address}).json()["message"]
    body = {"wallet_address": account.address, "signature": sign_message(account, message), "message": message}

    assert client.post("/api/v1/auth/wallet/login", json=body).status_code == 200
    client.cookies.clear()
    replay = client.post("/api/v1/auth/wallet/login", json=body)

    assert replay.status_code == 401
    assert replay.json()["error"]["message"] == "Sign-in message expired or already used; request a new one"


@pytest.mark.parametrize("path", ["/api/v1/auth/wallet/nonce", "/api/v1/auth/wallet/login"])
@pytest.mark.parametrize(
    "address",
    [
        pytest.param("0x" + "z" * 40, id="not-hex"),
        pytest.param("0x1234", id="too-short"),
    ],
)
def test_malformed_wallet_address_is_a_bad_request(client: TestClient, path: str, address: str) -> None:
    response = client.post(path, json={"wallet_address": address, "signature": "0x00", "message": "Nonce: abc"})

    assert response.status_code == 400
    assert response.json()["error"]["details"][0]["reason"] == "INVALID_REQUEST"
    assert "wallet_address" in response.json()["error"]["message"]


def test_message_that_is_not_valid_text_is_refused_not_a_server_error(client: TestClient) -> None:
    account = new_wallet()

    # "\ud800" is a lone surrogate: valid JSON, but not text that can be stored or compared.
    response = client.post(
        "/api/v1/auth/wallet/login",
        content=b'{"wallet_address": "%s", "signature": "0x00", "message": "Nonce: \\ud800"}'
        % account.address.encode(),
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 401
    assert response.json()["error"]["message"] == "Sign-in message is not the one issued to this wallet"


# ============ Public keys ============


def test_jwks_endpoint_serves_the_verification_keys(client: TestClient) -> None:
    response = client.get(JWKS_PATH)

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "public, max-age=300"
    assert response.json() == get_token_keys().verifier.jwks()
    assert [key["kid"] for key in response.json()["keys"]] == [get_token_keys().signer.key_id]


def test_a_service_holding_only_the_published_keys_can_verify_a_token(client: TestClient) -> None:
    token = _login(client)["access"]
    published = {key["kid"]: key for key in client.get(JWKS_PATH).json()["keys"]}

    jwk = published[jwt.get_unverified_header(token)["kid"]]
    public_key = Ed25519PublicKey.from_public_bytes(base64.urlsafe_b64decode(jwk["x"] + "="))
    payload = jwt.decode(token, public_key, algorithms=[jwk["alg"]], issuer=settings.JWT_ISSUER)

    assert payload["sub"] == str(ALICE.id)
    assert payload["token_type"] == "access"
