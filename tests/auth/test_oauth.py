"""
OAuth authorization of the MCP endpoint, over HTTP: discovery, the consent flow,
the token endpoint, and what the tokens of a grant open.

The services are the real ones, on the in-memory Redis and user repository.
"""

import base64
import hashlib
import json
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import fakeredis
import pytest
import time_machine
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx2 import Response

from app.core.exceptions import register_exception_handlers
from app.core.security.public_fetch import FetchedDocument
from services.auth.api.dependencies import CurrentUser, get_auth_service, get_oauth_config, get_oauth_service
from services.auth.api.mcp import MCP_PATH, TOOL_GET_CURRENT_USER, add_mcp
from services.auth.api.mcp.auth import Services
from services.auth.api.router import build_api_router
from services.auth.config import OAuthClientSettings, Settings
from services.auth.main import app as main_app
from services.auth.models.user import User
from services.auth.security import ACCESS_TOKEN_COOKIE_NAME, TOKEN_TYPE_MCP_ACCESS, issue_token
from services.auth.services.oauth import OAuthConfig, OAuthService, load_oauth_config
from services.auth.services.oauth_clients import ClientResolver, registered_clients
from services.auth.services.sessions import REFRESH_REUSE_GRACE

from .helpers import ACCESS_TOKEN_MINUTES, PASSWORD, FakeUserRepository, build_service, claims_of, password_user

ISSUER = "https://api.example.com"
RESOURCE = ISSUER + "/mcp"
LOGIN_URL = "https://app.example.com/login"
RESOURCE_METADATA_URL = ISSUER + "/.well-known/oauth-protected-resource/mcp"

CLIENT_ID = "local-cli"
REDIRECT_URI = "https://cli.example.com/callback"
LOOPBACK_REDIRECT_URI = "http://127.0.0.1/callback"
# A known client listed under the URL of its metadata document: used as configured, never fetched.
PINNED_CLIENT_ID = "https://tools.example.com/oauth/client.json"
# A client known only by the document it publishes.
DOCUMENT_CLIENT_ID = "https://agent.example.org/client.json"
DOCUMENT_REDIRECT_URI = "https://agent.example.org/done"

CONFIG = OAuthConfig(
    issuer=ISSUER,
    login_url=LOGIN_URL,
    client_metadata_documents=True,
    clients=registered_clients(
        [
            OAuthClientSettings(
                client_id=CLIENT_ID, name="Local CLI", redirect_uris=[REDIRECT_URI, LOOPBACK_REDIRECT_URI]
            ),
            OAuthClientSettings(
                client_id=PINNED_CLIENT_ID, name="Pinned Tools", redirect_uris=["https://tools.example.com/cb"]
            ),
        ]
    ),
)

# RFC 7636, appendix B: the pair of the shared contract.
VERIFIER = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
CHALLENGE = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
OTHER_VERIFIER = "x" * 43

ALICE = password_user("alice")
BOB = password_user("bob")

RAW_HEADERS = {"Accept": "application/json, text/event-stream"}


class Documents:
    """Stands in for the Internet: the metadata documents clients publish, and how often they were fetched."""

    def __init__(self) -> None:
        self.published: dict[str, dict[str, Any]] = {
            DOCUMENT_CLIENT_ID: {
                "client_id": DOCUMENT_CLIENT_ID,
                "client_name": "<script>alert('agent')</script> & Co",
                "redirect_uris": [DOCUMENT_REDIRECT_URI],
            }
        }
        self.fetched: list[str] = []

    async def fetch(self, client_id: str) -> FetchedDocument:
        self.fetched.append(client_id)
        return FetchedDocument(json.dumps(self.published[client_id]).encode(), "")


@pytest.fixture
def users() -> FakeUserRepository:
    return FakeUserRepository(ALICE, BOB)


@pytest.fixture
def documents() -> Documents:
    return Documents()


@pytest.fixture
def client(redis: fakeredis.FakeAsyncRedis, users: FakeUserRepository, documents: Documents) -> Iterator[TestClient]:
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(build_api_router(oauth_enabled=True))

    @app.get("/whoami")
    async def whoami(current_user: CurrentUser) -> dict[str, str]:
        return {"id": str(current_user.id)}

    def auth_service() -> Any:
        return build_service(redis, users)

    def oauth_service() -> OAuthService:
        resolver = ClientResolver(CONFIG.clients, redis, ISSUER, fetch=documents.fetch)
        return OAuthService(auth_service(), CONFIG, resolver)

    app.dependency_overrides[get_auth_service] = auth_service
    app.dependency_overrides[get_oauth_config] = lambda: CONFIG
    app.dependency_overrides[get_oauth_service] = oauth_service

    @asynccontextmanager
    async def mcp_services() -> AsyncIterator[Services]:
        yield Services(auth=auth_service(), oauth=oauth_service())

    add_mcp(app, oauth_enabled=True, services=mcp_services)
    # One event loop for the whole test, so the in-memory Redis is used from a single loop.
    with TestClient(app, raise_server_exceptions=False, follow_redirects=False) as test_client:
        yield test_client


# ============ Helpers: a browser and an MCP client ============


def _sign_in(client: TestClient, user: User = ALICE) -> dict[str, str]:
    """Sign a user in and return the Cookie header of their browser, plus the session's tokens."""
    response = client.post("/api/v1/auth/login", json={"username": user.username, "password": PASSWORD})
    assert response.status_code == 200, response.text
    access = response.cookies.get(ACCESS_TOKEN_COOKIE_NAME)
    refresh = response.cookies.get("refresh_token")
    client.cookies.clear()
    return {"Cookie": f"{ACCESS_TOKEN_COOKIE_NAME}={access}", "access": access, "refresh": refresh}


def _browser(session: dict[str, str]) -> dict[str, str]:
    return {"Cookie": session["Cookie"]}


def _authorization_request(**overrides: str | None) -> dict[str, str]:
    """The query of a valid authorization request; an override of None drops the parameter."""
    params: dict[str, str | None] = {
        "response_type": "code",
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "code_challenge": CHALLENGE,
        "code_challenge_method": "S256",
        "state": "st4te",
    }
    params.update(overrides)
    return {name: value for name, value in params.items() if value is not None}


def _request_id(page: Response) -> str:
    """Read the request ID out of a consent page."""
    assert page.status_code == 200, page.text
    return page.text.split('name="request_id" value="')[1].split('"')[0]


def _redirect(response: Response) -> tuple[str, dict[str, str]]:
    """Split a redirect into where it leads and its query parameters."""
    target = urlsplit(response.headers["Location"])
    return target._replace(query="").geturl(), {name: values[0] for name, values in parse_qs(target.query).items()}


def _approve(client: TestClient, session: dict[str, str], **request: str | None) -> str:
    """Take a signed-in user through the consent page and return the authorization code."""
    page = client.get("/oauth/authorize", params=_authorization_request(**request), headers=_browser(session))
    decided = client.post(
        "/oauth/authorize", data={"request_id": _request_id(page), "decision": "approve"}, headers=_browser(session)
    )
    assert decided.status_code == 303, decided.text
    return _redirect(decided)[1]["code"]


def _exchange(client: TestClient, authorization_code: str, **overrides: str) -> Response:
    form = {
        "grant_type": "authorization_code",
        "client_id": CLIENT_ID,
        "code": authorization_code,
        "code_verifier": VERIFIER,
        "redirect_uri": REDIRECT_URI,
    }
    return client.post("/oauth/token", data=form | overrides)


def _grant(client: TestClient, user: User = ALICE) -> dict[str, Any]:
    """Run the whole flow for a user and return the token response."""
    response = _exchange(client, _approve(client, _sign_in(client, user)))
    assert response.status_code == 200, response.text
    return response.json()


def _refresh(client: TestClient, refresh_token: str, client_id: str = CLIENT_ID) -> Response:
    return client.post(
        "/oauth/token", data={"grant_type": "refresh_token", "client_id": client_id, "refresh_token": refresh_token}
    )


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _call_tool(client: TestClient, headers: dict[str, str]) -> Response:
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": TOOL_GET_CURRENT_USER, "arguments": {}},
    }
    return client.post(MCP_PATH, json=body, headers=headers | RAW_HEADERS)


def _token_error(response: Response) -> tuple[int, str]:
    assert set(response.json()) == {"error", "error_description"}, response.text
    assert response.headers["Cache-Control"] == "no-store"
    return response.status_code, response.json()["error"]


# ============ Discovery ============


@pytest.mark.parametrize("path", ["/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"])
def test_protected_resource_metadata_names_the_authorization_server(client: TestClient, path: str) -> None:
    response = client.get(path)

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "public, max-age=300"
    assert response.json() == {
        "resource": RESOURCE,
        "authorization_servers": [ISSUER],
        "scopes_supported": ["mcp"],
        "bearer_methods_supported": ["header"],
    }


def test_authorization_server_metadata_describes_a_public_client_pkce_server(client: TestClient) -> None:
    response = client.get("/.well-known/oauth-authorization-server")

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "public, max-age=300"
    assert response.json() == {
        "issuer": ISSUER,
        "authorization_endpoint": ISSUER + "/oauth/authorize",
        "token_endpoint": ISSUER + "/oauth/token",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none"],
        "scopes_supported": ["mcp"],
        "authorization_response_iss_parameter_supported": True,
        "client_id_metadata_document_supported": True,
    }
    # Dynamic client registration is not offered.
    assert "registration_endpoint" not in response.json()


# ============ The whole flow ============


def test_user_grants_a_client_access_and_the_client_calls_a_tool(client: TestClient) -> None:
    # 1. Without a token the endpoint says where to get one.
    challenged = _call_tool(client, {})
    assert challenged.status_code == 401
    assert challenged.headers["WWW-Authenticate"] == f'Bearer resource_metadata="{RESOURCE_METADATA_URL}", scope="mcp"'

    # 2. The client sends the user's browser to the consent page.
    session = _sign_in(client)
    page = client.get("/oauth/authorize", params=_authorization_request(), headers=_browser(session))
    assert page.status_code == 200
    assert page.headers["Content-Type"].startswith("text/html")
    for shown in ("Allow Local CLI to access your account?", "cli.example.com", "alice"):
        assert shown in page.text
    assert "this service&#x27;s configuration (local-cli)" in page.text

    # 3. The user approves; the browser goes back to the client with a code.
    decided = client.post(
        "/oauth/authorize", data={"request_id": _request_id(page), "decision": "approve"}, headers=_browser(session)
    )
    assert decided.status_code == 303
    assert decided.headers["Cache-Control"] == "no-store"
    target, answer = _redirect(decided)
    assert target == REDIRECT_URI
    assert set(answer) == {"code", "state", "iss"}
    assert (answer["state"], answer["iss"]) == ("st4te", ISSUER)

    # 4. The client trades the code for tokens.
    response = _exchange(client, answer["code"], resource=RESOURCE)
    assert response.status_code == 200, response.text
    assert (response.headers["Cache-Control"], response.headers["Pragma"]) == ("no-store", "no-cache")
    tokens = response.json()
    assert set(tokens) == {"access_token", "token_type", "expires_in", "refresh_token", "scope"}
    assert (tokens["token_type"], tokens["scope"], tokens["expires_in"]) == ("Bearer", "mcp", ACCESS_TOKEN_MINUTES * 60)

    access, refresh = claims_of(tokens["access_token"]), claims_of(tokens["refresh_token"])
    assert set(access) == {"iss", "sub", "iat", "exp", "token_type", "sid", "aud", "client_id", "scope"}
    assert set(refresh) == set(access) | {"jti"}
    assert (access["token_type"], refresh["token_type"]) == ("mcp_access", "mcp_refresh")
    for claims in (access, refresh):
        assert (claims["sub"], claims["aud"], claims["client_id"], claims["scope"]) == (
            str(ALICE.id),
            RESOURCE,
            CLIENT_ID,
            "mcp",
        )
    # The grant is a session of its own, not the browser's.
    assert access["sid"] == refresh["sid"] != claims_of(session["access"])["sid"]

    # 5. The access token opens the MCP endpoint, as the user who granted it.
    called = _call_tool(client, _bearer(tokens["access_token"]))
    assert called.status_code == 200, called.text
    assert called.json()["result"]["structuredContent"]["id"] == str(ALICE.id)


def test_loopback_redirect_may_use_any_port(client: TestClient) -> None:
    # A native application listens on whatever port the system hands it (RFC 8252).
    session, redirect_uri = _sign_in(client), "http://127.0.0.1:51789/callback"

    code = _approve(client, session, redirect_uri=redirect_uri)

    assert _exchange(client, code, redirect_uri=redirect_uri).status_code == 200
    # Elsewhere the port is part of the URI like everything else.
    other = client.get(
        "/oauth/authorize",
        params=_authorization_request(redirect_uri="https://cli.example.com:8443/callback"),
        headers=_browser(session),
    )
    assert other.status_code == 400


# ============ The authorization endpoint ============


def test_authorization_accepts_extra_query_parameters(client: TestClient) -> None:
    session = _sign_in(client)
    query = _authorization_request(prompt="consent", state="a+b / c")

    page = client.get("/oauth/authorize", params=query, headers=_browser(session))
    response = client.post(
        "/oauth/authorize", data={"request_id": _request_id(page), "decision": "deny"}, headers=_browser(session)
    )

    assert response.status_code == 303
    target, params = _redirect(response)
    assert target == REDIRECT_URI
    assert params["state"] == query["state"]
    assert "prompt" not in params


def test_anonymous_browser_is_sent_to_sign_in_and_nothing_is_fetched(client: TestClient, documents: Documents) -> None:
    query = _authorization_request(client_id=DOCUMENT_CLIENT_ID, redirect_uri=DOCUMENT_REDIRECT_URI)

    response = client.get("/oauth/authorize", params=query)

    assert response.status_code == 302
    assert response.headers["Cache-Control"] == "no-store"
    target, params = _redirect(response)
    assert target == LOGIN_URL
    # The sign-in page comes back to this very request.
    returned = urlsplit(params["return_to"])
    assert returned._replace(query="").geturl() == ISSUER + "/oauth/authorize"
    assert {name: values[0] for name, values in parse_qs(returned.query).items()} == query
    # A stranger cannot make the server fetch anything.
    assert documents.fetched == []


@pytest.mark.parametrize("cookie", ["not-a-token", "refresh"], ids=["garbage", "refresh-token-in-the-access-cookie"])
def test_invalid_session_cookie_counts_as_not_signed_in(client: TestClient, cookie: str) -> None:
    value = _sign_in(client)["refresh"] if cookie == "refresh" else cookie

    response = client.get(
        "/oauth/authorize", params=_authorization_request(), headers={"Cookie": f"{ACCESS_TOKEN_COOKIE_NAME}={value}"}
    )

    assert response.status_code == 302
    assert _redirect(response)[0] == LOGIN_URL


def test_disabled_user_and_bearer_token_do_not_count_as_a_browser_session(
    client: TestClient, users: FakeUserRepository
) -> None:
    session = _sign_in(client)

    by_header = client.get("/oauth/authorize", params=_authorization_request(), headers=_bearer(session["access"]))
    users.users[ALICE.id] = User(id=ALICE.id, username="alice", hashed_password=ALICE.hashed_password, is_active=False)
    disabled = client.get("/oauth/authorize", params=_authorization_request(), headers=_browser(session))

    assert (by_header.status_code, disabled.status_code) == (302, 302)
    assert _redirect(by_header)[0] == _redirect(disabled)[0] == LOGIN_URL


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        pytest.param({"client_id": None}, "client_id is required", id="no-client"),
        pytest.param({"client_id": "nobody"}, "unknown client", id="unknown-client"),
        pytest.param(
            {"redirect_uri": "https://evil.example.net/callback"},
            "redirect_uri is not registered for this client",
            id="redirect-uri-of-someone-else",
        ),
        pytest.param({"redirect_uri": None}, "redirect_uri is not registered for this client", id="no-redirect-uri"),
        pytest.param(
            {"redirect_uri": REDIRECT_URI + "/"}, "redirect_uri is not registered for this client", id="not-exact"
        ),
    ],
)
def test_unknown_client_or_redirect_uri_gets_an_error_page_and_no_redirect(
    client: TestClient, overrides: dict[str, str | None], message: str
) -> None:
    session = _sign_in(client)

    response = client.get("/oauth/authorize", params=_authorization_request(**overrides), headers=_browser(session))

    # The browser must not be sent to a redirect URI nobody vouched for.
    assert response.status_code == 400
    assert "Location" not in response.headers
    assert response.headers["Content-Type"].startswith("text/html")
    assert message in response.text


@pytest.mark.parametrize(
    ("overrides", "error"),
    [
        pytest.param({"response_type": "token"}, "unsupported_response_type", id="implicit-flow"),
        pytest.param({"response_type": None}, "unsupported_response_type", id="no-response-type"),
        pytest.param({"code_challenge": None}, "invalid_request", id="no-pkce"),
        pytest.param({"code_challenge_method": "plain"}, "invalid_request", id="plain-pkce"),
        pytest.param({"code_challenge_method": None}, "invalid_request", id="no-pkce-method"),
        pytest.param({"code_challenge": "too-short"}, "invalid_request", id="malformed-challenge"),
        pytest.param({"scope": "mcp admin"}, "invalid_scope", id="another-scope"),
        pytest.param({"resource": "https://other.example.com/mcp"}, "invalid_target", id="another-resource"),
    ],
)
def test_other_invalid_requests_are_answered_to_the_client(
    client: TestClient, overrides: dict[str, str | None], error: str
) -> None:
    session = _sign_in(client)

    response = client.get("/oauth/authorize", params=_authorization_request(**overrides), headers=_browser(session))

    assert response.status_code == 302
    target, answer = _redirect(response)
    assert target == REDIRECT_URI
    assert set(answer) == {"error", "error_description", "state", "iss"}
    assert (answer["error"], answer["state"], answer["iss"]) == (error, "st4te", ISSUER)


def test_scope_and_resource_default_to_the_only_ones_there_are(client: TestClient) -> None:
    session = _sign_in(client)

    explicit = client.get(
        "/oauth/authorize", params=_authorization_request(scope="mcp", resource=RESOURCE), headers=_browser(session)
    )
    code = _approve(client, session, scope=None, resource=None, state=None)

    assert explicit.status_code == 200
    tokens = _exchange(client, code).json()
    assert tokens["scope"] == "mcp"
    assert claims_of(tokens["access_token"])["aud"] == RESOURCE


def test_consent_page_is_safe_to_show(client: TestClient, documents: Documents) -> None:
    session = _sign_in(client)

    page = client.get(
        "/oauth/authorize",
        params=_authorization_request(client_id=DOCUMENT_CLIENT_ID, redirect_uri=DOCUMENT_REDIRECT_URI),
        headers=_browser(session),
    )

    assert page.status_code == 200
    # Whatever a client calls itself is shown as text and never becomes markup.
    assert "<script>" not in page.text
    assert "&lt;script&gt;alert(&#x27;agent&#x27;)&lt;/script&gt; &amp; Co" in page.text
    # A client known by its document is identified by the site that publishes it.
    assert "<dd>agent.example.org</dd>" in page.text
    # Never cached, never framed, nothing loaded from anywhere.
    assert page.headers["Cache-Control"] == "no-store"
    assert page.headers["X-Frame-Options"] == "DENY"
    policy = page.headers["Content-Security-Policy"]
    assert "default-src 'none'" in policy and "frame-ancestors 'none'" in policy
    # form-action would also apply to the redirect that follows the form post.
    assert "form-action" not in policy
    style = page.text.split("<style>")[1].split("</style>")[0]
    assert f"'sha256-{base64.b64encode(hashlib.sha256(style.encode()).digest()).decode()}'" in policy
    for external in ("<script", "<img", "<link", "src=", "http://", "https://"):
        assert external not in page.text
    assert documents.fetched == [DOCUMENT_CLIENT_ID]


def test_pre_registered_client_named_by_a_document_url_is_used_as_configured(
    client: TestClient, documents: Documents
) -> None:
    session = _sign_in(client)

    page = client.get(
        "/oauth/authorize",
        params=_authorization_request(client_id=PINNED_CLIENT_ID, redirect_uri="https://tools.example.com/cb"),
        headers=_browser(session),
    )

    assert page.status_code == 200
    assert "Allow Pinned Tools to access your account?" in page.text
    # Its identity comes from the settings, and the page says so instead of naming the host.
    assert f"this service&#x27;s configuration ({PINNED_CLIENT_ID})" in page.text
    assert documents.fetched == []


def test_user_denies(client: TestClient) -> None:
    session = _sign_in(client)
    page = client.get("/oauth/authorize", params=_authorization_request(), headers=_browser(session))

    response = client.post(
        "/oauth/authorize", data={"request_id": _request_id(page), "decision": "deny"}, headers=_browser(session)
    )

    assert response.status_code == 303
    target, answer = _redirect(response)
    assert target == REDIRECT_URI
    assert set(answer) == {"error", "error_description", "state", "iss"}
    assert (answer["error"], answer["state"], answer["iss"]) == ("access_denied", "st4te", ISSUER)


def test_consent_page_is_answered_once_and_only_by_the_user_it_was_shown_to(client: TestClient) -> None:
    alice, bob = _sign_in(client, ALICE), _sign_in(client, BOB)
    page = client.get("/oauth/authorize", params=_authorization_request(), headers=_browser(alice))
    answer = {"request_id": _request_id(page), "decision": "approve"}

    # Bob posts the answer to a page that was shown to Alice: refused, and the request is spent.
    by_bob = client.post("/oauth/authorize", data=answer, headers=_browser(bob))
    by_alice = client.post("/oauth/authorize", data=answer, headers=_browser(alice))

    for response in (by_bob, by_alice):
        assert response.status_code == 400
        assert "Location" not in response.headers
        assert "expired or was already answered" in response.text


@pytest.mark.parametrize(
    ("signed_in", "form", "status"),
    [
        pytest.param(False, {"decision": "approve"}, 401, id="not-signed-in"),
        pytest.param(True, {"decision": "maybe"}, 400, id="malformed-decision"),
        pytest.param(True, {}, 400, id="no-decision"),
        pytest.param(True, {"decision": "approve", "request_id": "never-issued"}, 400, id="unknown-request"),
        pytest.param(True, {"decision": "approve", "request_id": ""}, 400, id="empty-request"),
    ],
)
def test_malformed_or_stale_decision_gets_an_error_page(
    client: TestClient, signed_in: bool, form: dict[str, str], status: int
) -> None:
    session = _sign_in(client)
    page = client.get("/oauth/authorize", params=_authorization_request(), headers=_browser(session))
    form = {"request_id": _request_id(page)} | form

    response = client.post("/oauth/authorize", data=form, headers=_browser(session) if signed_in else {})

    assert response.status_code == status
    assert "Location" not in response.headers
    assert response.headers["Content-Type"].startswith("text/html")


def test_consent_page_expires(client: TestClient, clock: time_machine.Traveller) -> None:
    session = _sign_in(client)
    page = client.get("/oauth/authorize", params=_authorization_request(), headers=_browser(session))
    clock.shift(timedelta(minutes=10, seconds=1))
    session = _sign_in(client)

    response = client.post(
        "/oauth/authorize", data={"request_id": _request_id(page), "decision": "approve"}, headers=_browser(session)
    )

    assert response.status_code == 400


def test_cross_origin_post_to_the_consent_endpoint_is_rejected() -> None:
    # The application's cross-origin write protection covers the endpoint: another site
    # cannot post an approval with the user's cookie.
    response = TestClient(main_app, raise_server_exceptions=False).post(
        "/oauth/authorize",
        data={"request_id": "any", "decision": "approve"},
        headers={"Sec-Fetch-Site": "cross-site", "Origin": "https://evil.example.net"},
    )

    assert response.status_code == 403
    assert response.json()["error"]["details"][0]["reason"] == "PERMISSION_DENIED"


# ============ The token endpoint: authorization codes ============


def test_wrong_verifier_is_refused_and_spends_the_code(client: TestClient) -> None:
    code = _approve(client, _sign_in(client))

    wrong = _exchange(client, code, code_verifier=OTHER_VERIFIER)
    right = _exchange(client, code)

    assert _token_error(wrong) == (400, "invalid_grant")
    # One attempt, right or wrong: a leaked code cannot be tried against several verifiers.
    assert _token_error(right) == (400, "invalid_grant")


def test_authorization_code_works_once(client: TestClient) -> None:
    code = _approve(client, _sign_in(client))

    assert _exchange(client, code).status_code == 200
    assert _token_error(_exchange(client, code)) == (400, "invalid_grant")


def test_authorization_code_expires_after_a_minute(client: TestClient, clock: time_machine.Traveller) -> None:
    code = _approve(client, _sign_in(client))
    clock.shift(timedelta(seconds=61))

    assert _token_error(_exchange(client, code)) == (400, "invalid_grant")


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        pytest.param({"client_id": PINNED_CLIENT_ID}, (400, "invalid_grant"), id="another-client"),
        pytest.param({"redirect_uri": LOOPBACK_REDIRECT_URI}, (400, "invalid_grant"), id="another-redirect-uri"),
        pytest.param({"resource": "https://other.example.com/mcp"}, (400, "invalid_target"), id="another-resource"),
        pytest.param({"code": "never-issued"}, (400, "invalid_grant"), id="unknown-code"),
        pytest.param({"client_id": "nobody"}, (401, "invalid_client"), id="unknown-client"),
        pytest.param({"client_id": ""}, (400, "invalid_request"), id="no-client"),
        pytest.param({"code_verifier": ""}, (400, "invalid_request"), id="no-verifier"),
        pytest.param({"grant_type": "password"}, (400, "unsupported_grant_type"), id="another-grant-type"),
        # Only public clients exist: one that tries to authenticate expects another kind of server.
        pytest.param({"client_secret": "s3cret"}, (401, "invalid_client"), id="client-secret"),
        pytest.param({"client_assertion": "eyJ"}, (401, "invalid_client"), id="client-assertion"),
    ],
)
def test_code_exchange_is_refused(client: TestClient, overrides: dict[str, str], expected: tuple[int, str]) -> None:
    code = _approve(client, _sign_in(client))

    assert _token_error(_exchange(client, code, **overrides)) == expected


def test_token_endpoint_takes_a_form_from_a_client_that_does_not_authenticate(client: TestClient) -> None:
    code = _approve(client, _sign_in(client))
    form = {"grant_type": "authorization_code", "client_id": CLIENT_ID, "code": code}

    with_basic = client.post("/oauth/token", data=form, headers={"Authorization": "Basic bG9jYWwtY2xpOnNlY3JldA=="})
    as_json = client.post("/oauth/token", json=form)

    assert _token_error(with_basic) == (401, "invalid_client")
    assert _token_error(as_json) == (400, "invalid_request")


def test_code_of_a_user_who_was_disabled_meanwhile_is_refused(client: TestClient, users: FakeUserRepository) -> None:
    code = _approve(client, _sign_in(client))
    users.users[ALICE.id] = User(id=ALICE.id, username="alice", hashed_password=ALICE.hashed_password, is_active=False)

    assert _token_error(_exchange(client, code)) == (400, "invalid_grant")


# ============ The token endpoint: refresh tokens ============


def test_refresh_rotates_the_tokens_of_the_grant(client: TestClient, clock: time_machine.Traveller) -> None:
    first = _grant(client)
    clock.shift(REFRESH_REUSE_GRACE + timedelta(seconds=1))

    response = _refresh(client, first["refresh_token"])

    assert response.status_code == 200, response.text
    second = response.json()
    assert set(second) == {"access_token", "token_type", "expires_in", "refresh_token", "scope"}
    old, new = claims_of(first["refresh_token"]), claims_of(second["refresh_token"])
    assert (new["sid"], new["client_id"], new["aud"], new["token_type"]) == (
        old["sid"],
        CLIENT_ID,
        RESOURCE,
        "mcp_refresh",
    )
    assert new["jti"] != old["jti"]
    assert _call_tool(client, _bearer(second["access_token"])).status_code == 200


def test_reused_refresh_token_ends_the_grant(client: TestClient, clock: time_machine.Traveller) -> None:
    first = _grant(client)
    second = _refresh(client, first["refresh_token"]).json()
    clock.shift(REFRESH_REUSE_GRACE + timedelta(seconds=1))

    # The old refresh token comes back after the grace period: it was copied.
    reused = _refresh(client, first["refresh_token"])

    assert _token_error(reused) == (400, "invalid_grant")
    assert _token_error(_refresh(client, second["refresh_token"])) == (400, "invalid_grant")
    assert _call_tool(client, _bearer(second["access_token"])).status_code == 401


def test_concurrent_refresh_within_the_grace_period_gets_the_current_tokens(client: TestClient) -> None:
    first = _grant(client)

    second, again = _refresh(client, first["refresh_token"]), _refresh(client, first["refresh_token"])

    assert (second.status_code, again.status_code) == (200, 200)
    assert claims_of(again.json()["refresh_token"])["jti"] == claims_of(second.json()["refresh_token"])["jti"]


def test_refresh_is_refused_for_another_client_and_for_other_kinds_of_tokens(client: TestClient) -> None:
    session, grant = _sign_in(client), _grant(client)

    refusals = [
        # The token names the client it was issued to; the client is not resolved again.
        _refresh(client, grant["refresh_token"], client_id=PINNED_CLIENT_ID),
        _refresh(client, grant["refresh_token"], client_id="nobody"),
        _refresh(client, grant["access_token"]),
        # A browser session's refresh token continues a browser session, not a grant.
        _refresh(client, session["refresh"]),
        _refresh(client, "not-a-token"),
    ]

    assert [_token_error(response) for response in refusals] == [(400, "invalid_grant")] * 5
    assert _token_error(_refresh(client, "")) == (400, "invalid_request")
    # None of the refusals spent the real token.
    assert _refresh(client, grant["refresh_token"]).status_code == 200


# ============ What the tokens open ============


def test_grant_tokens_do_not_open_the_api_and_session_tokens_do_not_open_the_mcp_endpoint(client: TestClient) -> None:
    session, grant = _sign_in(client), _grant(client)

    # The session token works where it belongs, and so does the grant's.
    assert client.get("/whoami", headers=_bearer(session["access"])).status_code == 200
    assert _call_tool(client, _bearer(grant["access_token"])).status_code == 200

    # A grant's tokens open nothing but the MCP endpoint.
    for token in (grant["access_token"], grant["refresh_token"]):
        assert client.get("/whoami", headers=_bearer(token)).status_code == 401
        assert client.get("/whoami", headers={"Cookie": f"{ACCESS_TOKEN_COOKIE_NAME}={token}"}).status_code == 401
    as_session_refresh = client.post(
        "/api/v1/auth/refresh", headers={"Cookie": f"refresh_token={grant['refresh_token']}"}
    )
    assert as_session_refresh.status_code == 401

    # A browser session's tokens never open the MCP endpoint, in the header or as a cookie.
    for headers in (_bearer(session["access"]), _bearer(session["refresh"]), _browser(session)):
        assert _call_tool(client, headers).status_code == 401
    # Nor does the grant's refresh token.
    assert _call_tool(client, _bearer(grant["refresh_token"])).status_code == 401


def test_refused_token_is_answered_with_an_invalid_token_challenge(client: TestClient) -> None:
    grant = _grant(client)
    sid = claims_of(grant["access_token"])["sid"]

    def access_token(**claims: Any) -> str:
        """An access token of the live grant, signed by this service, with some claims changed."""
        defaults = {"aud": RESOURCE, "client_id": CLIENT_ID, "scope": "mcp"}
        return issue_token(
            str(ALICE.id), TOKEN_TYPE_MCP_ACCESS, timedelta(minutes=5), session_id=sid, claims=defaults | claims
        )

    refused = {
        "another-audience": access_token(aud="https://other.example.com/mcp"),
        "audience-of-the-issuer-itself": access_token(aud=ISSUER),
        "no-audience": access_token(aud=None),
        "garbage": "not-a-token",
    }

    assert _call_tool(client, _bearer(access_token())).status_code == 200
    for case, token in refused.items():
        response = _call_tool(client, _bearer(token))
        assert response.status_code == 401, case
        assert response.headers["WWW-Authenticate"] == (
            f'Bearer error="invalid_token", resource_metadata="{RESOURCE_METADATA_URL}", scope="mcp"'
        ), case
        assert response.json()["error"]["details"][0]["reason"] == "UNAUTHENTICATED", case


def test_logout_all_ends_the_grants_of_the_user_too(client: TestClient) -> None:
    session, grant, bobs = _sign_in(client), _grant(client, ALICE), _grant(client, BOB)

    response = client.post("/api/v1/auth/logout-all", headers=_browser(session))

    assert response.status_code == 204
    assert _call_tool(client, _bearer(grant["access_token"])).status_code == 401
    assert _token_error(_refresh(client, grant["refresh_token"])) == (400, "invalid_grant")
    # Another user's grant is untouched.
    assert _call_tool(client, _bearer(bobs["access_token"])).status_code == 200


def test_grant_of_a_disabled_user_stops_working(client: TestClient, users: FakeUserRepository) -> None:
    grant = _grant(client)
    users.users[ALICE.id] = User(id=ALICE.id, username="alice", hashed_password=ALICE.hashed_password, is_active=False)

    assert _call_tool(client, _bearer(grant["access_token"])).status_code == 401
    assert _token_error(_refresh(client, grant["refresh_token"])) == (400, "invalid_grant")


def test_access_token_expires(client: TestClient, clock: time_machine.Traveller) -> None:
    grant = _grant(client)
    clock.shift(timedelta(minutes=ACCESS_TOKEN_MINUTES, seconds=1))

    assert _call_tool(client, _bearer(grant["access_token"])).status_code == 401
    assert _refresh(client, grant["refresh_token"]).status_code == 200


# ============ Storage failures are not refusals ============


def test_storage_failure_is_a_server_error_everywhere(
    client: TestClient, redis_server: fakeredis.FakeServer, error_body: Any
) -> None:
    # A 401 or an invalid_grant would make clients throw away tokens and codes that are in fact good.
    session = _sign_in(client)
    code, grant = _approve(client, session), _grant(client)
    internal = error_body(500, "INTERNAL", "INTERNAL_ERROR", "Internal server error")
    redis_server.connected = False

    responses = {
        "authorize": client.get("/oauth/authorize", params=_authorization_request(), headers=_browser(session)),
        "decide": client.post(
            "/oauth/authorize", data={"request_id": "any", "decision": "approve"}, headers=_browser(session)
        ),
        "exchange": _exchange(client, code),
        "refresh": _refresh(client, grant["refresh_token"]),
        "mcp": _call_tool(client, _bearer(grant["access_token"])),
    }

    for step, response in responses.items():
        assert response.status_code == 500, step
        assert response.json() == internal, step

    redis_server.connected = True
    # Nothing was spent or revoked by the outage.
    assert _exchange(client, code).status_code == 200
    assert _refresh(client, grant["refresh_token"]).status_code == 200
    assert _call_tool(client, _bearer(grant["access_token"])).status_code == 200


# ============ Settings ============


def _load(environment: str = "development", **overrides: Any) -> OAuthConfig:
    """The OAuth configuration of settings built from explicit values only, whatever the local .env holds."""
    values: dict[str, Any] = {
        "MCP_OAUTH_ISSUER": "http://localhost:8000",
        "MCP_OAUTH_LOGIN_URL": "http://localhost:5173/login",
        "MCP_OAUTH_CLIENTS": [],
    }
    return load_oauth_config(Settings(_env_file=None, **(values | overrides)), environment=environment)


def test_oauth_defaults_work_for_local_development() -> None:
    defaults = {name: field.default for name, field in Settings.model_fields.items() if name.startswith("MCP_OAUTH_")}

    assert defaults == {
        "MCP_OAUTH_ENABLED": True,
        "MCP_OAUTH_ISSUER": "http://localhost:8000",
        "MCP_OAUTH_LOGIN_URL": "http://localhost:5173/login",
        "MCP_OAUTH_CLIENTS": [],
        "MCP_OAUTH_CLIENT_METADATA_DOCUMENTS": True,
    }
    config = _load()
    assert (config.issuer, config.resource) == ("http://localhost:8000", "http://localhost:8000/mcp")
    assert config.resource_metadata_url == "http://localhost:8000/.well-known/oauth-protected-resource/mcp"


def test_clients_are_read_from_a_json_list(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "MCP_OAUTH_CLIENTS",
        '[{"client_id": "https://claude.ai/oauth/claude-code-client-metadata", "name": "Claude Code", '
        '"redirect_uris": ["http://localhost/callback", "http://127.0.0.1/callback"]}]',
    )

    config = load_oauth_config(
        Settings(_env_file=None, MCP_OAUTH_ISSUER="https://api.example.com"), environment="development"
    )

    (client,) = config.clients.values()
    # A client may be listed under the URL of its metadata document.
    assert client.client_id == "https://claude.ai/oauth/claude-code-client-metadata"
    assert (client.name, client.registered) == ("Claude Code", True)
    assert client.allows_redirect("http://localhost:43123/callback")


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        pytest.param({"MCP_OAUTH_ISSUER": ""}, "MCP_OAUTH_ISSUER must be an absolute", id="no-issuer"),
        pytest.param({"MCP_OAUTH_ISSUER": "api.example.com"}, "MCP_OAUTH_ISSUER must be an absolute", id="no-scheme"),
        pytest.param({"MCP_OAUTH_ISSUER": "ftp://api.example.com"}, "MCP_OAUTH_ISSUER must be", id="not-http"),
        pytest.param({"MCP_OAUTH_ISSUER": "https://api.example.com/"}, "bare origin", id="trailing-slash"),
        pytest.param({"MCP_OAUTH_ISSUER": "https://api.example.com/v1"}, "bare origin", id="path"),
        pytest.param({"MCP_OAUTH_ISSUER": "https://api.example.com?x=1"}, "bare origin", id="query"),
        pytest.param({"MCP_OAUTH_ISSUER": "https://api.example.com#x"}, "bare origin", id="fragment"),
        pytest.param({"MCP_OAUTH_ISSUER": "https://user@api.example.com"}, "bare origin", id="credentials"),
        pytest.param(
            {"MCP_OAUTH_ISSUER": "http://api.example.com", "environment": "production"},
            "must use https in production",
            id="http-in-production",
        ),
        pytest.param({"MCP_OAUTH_LOGIN_URL": "/login"}, "MCP_OAUTH_LOGIN_URL must be", id="relative-login-url"),
        pytest.param(
            {"MCP_OAUTH_CLIENTS": [{"client_id": "cli", "name": " ", "redirect_uris": ["https://a.example/cb"]}]},
            "client 'cli': name is required",
            id="client-without-a-name",
        ),
        pytest.param(
            {"MCP_OAUTH_CLIENTS": [{"client_id": "cli", "name": "CLI", "redirect_uris": []}]},
            "redirect_uris needs at least one URI",
            id="client-without-redirect-uris",
        ),
        pytest.param(
            {"MCP_OAUTH_CLIENTS": [{"client_id": "cli", "name": "CLI", "redirect_uris": ["http://cli.example/cb"]}]},
            "must be https, or http on localhost",
            id="client-with-a-plain-http-redirect",
        ),
        pytest.param(
            {"MCP_OAUTH_CLIENTS": [{"client_id": "cli", "name": "CLI", "redirect_uris": ["myapp://callback"]}]},
            "must be https, or http on localhost",
            id="client-with-a-custom-scheme-redirect",
        ),
        pytest.param(
            {
                "MCP_OAUTH_CLIENTS": [
                    {"client_id": "cli", "name": "CLI", "redirect_uris": ["https://a.example/cb"]},
                    {"client_id": "cli", "name": "CLI again", "redirect_uris": ["https://b.example/cb"]},
                ]
            },
            "is listed twice",
            id="client-listed-twice",
        ),
    ],
)
def test_unusable_oauth_settings_stop_the_startup(overrides: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        _load(**overrides)


def test_production_accepts_an_https_issuer() -> None:
    config = _load(environment="production", MCP_OAUTH_ISSUER="https://api.example.com")

    assert config.resource == "https://api.example.com/mcp"
