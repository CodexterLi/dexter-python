"""The MCP endpoint for AI agents, driven by the SDK's own client against the ASGI app in memory."""

import asyncio
import json
import runpy
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from app.config.settings import settings
from app.core.exceptions import register_exception_handlers
from app.core.tracing import http_telemetry
from app.http import dependencies
from services.auth.api.mcp import MCP_PATH, TOOL_GET_CURRENT_USER, TOOL_LIST_API_KEYS, add_mcp
from services.auth.api.mcp import auth as mcp_auth
from services.auth.api.mcp.auth import Services
from services.auth.api.router import build_api_router
from services.auth.config import Settings as AuthSettings
from services.auth.config import settings as auth_settings
from services.auth.main import app as auth_app
from services.auth.models.api_key import ApiKey
from services.auth.models.user import User
from services.auth.security import ACCESS_TOKEN_COOKIE_NAME
from services.auth.services import InvalidTokenException
from services.auth.services.oauth import OAuthConfig

ErrorBody = Callable[[int, str, str, str], dict[str, Any]]

CREATED = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)

ALICE = User(
    id=uuid.uuid7(),
    username="alice",
    email="alice@example.com",
    is_active=True,
    hashed_password="bcrypt-hash-of-alice",
    totp_secret="totp-secret-of-alice",
    created_at=CREATED,
)
BOB = User(
    id=uuid.uuid7(),
    username="0xbbbb...bbbb",
    email="bob@wallet.local",
    wallet_address="0x" + "b" * 40,
    is_active=True,
    created_at=CREATED,
)
CAROL = User(id=uuid.uuid7(), username="carol", email="carol@example.com", is_active=False, created_at=CREATED)

# How an agent proves whom it acts for: an API key and its secret, or an OAuth access token
# the user granted it. SESSION_TOKENS are what a browser holds after a login: no agent's credential.
API_KEYS = {"dk_alice": ("alice-secret", ALICE), "dk_bob": ("bob-secret", BOB)}
TOKENS = {"alice-token": ALICE, "bob-token": BOB}
SESSION_TOKENS = {"alice-session": ALICE}

ISSUER = "https://api.example.com"
CHALLENGE = f'resource_metadata="{ISSUER}/.well-known/oauth-protected-resource/mcp", scope="mcp"'

ALICE_KEYS = [
    ApiKey(
        id=uuid.uuid7(),
        user_id=ALICE.id,
        name="ci",
        key="dk_alice",
        secret_hash="bcrypt-hash-of-the-ci-secret",
        is_active=True,
        expires_at=CREATED + timedelta(days=30),
        last_used_at=CREATED + timedelta(hours=1),
        created_at=CREATED,
    ),
    ApiKey(
        id=uuid.uuid7(),
        user_id=ALICE.id,
        name="laptop",
        key="dk_alice_laptop",
        secret_hash="bcrypt-hash-of-the-laptop-secret",
        is_active=False,
        created_at=CREATED,
    ),
]


class FakeAuthService:
    """Stands in for AuthService: who a credential belongs to, and each user's API keys."""

    def __init__(self) -> None:
        self.keys: dict[uuid.UUID, list[ApiKey]] = {ALICE.id: ALICE_KEYS, BOB.id: []}
        self.storage_error: Exception | None = None  # raised while authenticating when set
        self.list_error: BaseException | None = None  # raised while listing API keys when set

    async def authenticate(self, access_token: str) -> User:
        if access_token not in SESSION_TOKENS:
            raise InvalidTokenException()
        return SESSION_TOKENS[access_token]

    async def authenticate_api_key(self, key: str, secret: str) -> User:
        if self.storage_error is not None:
            raise self.storage_error
        expected_secret, user = API_KEYS.get(key, (None, None))
        if user is None or secret != expected_secret:
            raise ValueError("Invalid API secret")
        return user

    async def list_api_keys(self, user_id: uuid.UUID) -> list[ApiKey]:
        if self.list_error is not None:
            raise self.list_error
        return self.keys[user_id]


class FakeOAuthService:
    """Stands in for OAuthService: which user an OAuth access token was granted by."""

    config = OAuthConfig(
        issuer=ISSUER, login_url="https://app.example.com/login", client_metadata_documents=False, clients={}
    )

    def __init__(self, auth_service: FakeAuthService) -> None:
        self.auth_service = auth_service

    async def authenticate(self, access_token: str) -> User:
        if self.auth_service.storage_error is not None:
            raise self.auth_service.storage_error
        if access_token not in TOKENS:
            raise InvalidTokenException()
        return TOKENS[access_token]


@pytest.fixture
def service() -> FakeAuthService:
    return FakeAuthService()


def _app(service: FakeAuthService, *, oauth_enabled: bool = True) -> FastAPI:
    app = FastAPI(telemetry=http_telemetry())
    register_exception_handlers(app)
    app.include_router(build_api_router(oauth_enabled=oauth_enabled))

    @asynccontextmanager
    async def services() -> AsyncIterator[Any]:
        yield Services(auth=service, oauth=FakeOAuthService(service) if oauth_enabled else None)

    add_mcp(app, oauth_enabled=oauth_enabled, services=services)
    return app


@pytest.fixture
def app(service: FakeAuthService) -> FastAPI:
    return _app(service)


@asynccontextmanager
async def _http(app: FastAPI, headers: dict[str, str] | None = None) -> AsyncIterator[httpx2.AsyncClient]:
    """An HTTP client that talks to the running app in memory; server errors come back as responses."""
    transport = httpx2.ASGITransport(app=app, raise_app_exceptions=False)
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(transport=transport, base_url="http://testserver", headers=headers) as http,
    ):
        yield http


@asynccontextmanager
async def _agent(app: FastAPI, headers: dict[str, str]) -> AsyncIterator[Client]:
    """An MCP client connected to the endpoint with the given credentials."""
    async with (
        _http(app, headers) as http,
        Client(streamable_http_client(f"http://testserver{MCP_PATH}", http_client=http)) as client,
    ):
        yield client


def _key(name: str, secret: str) -> dict[str, str]:
    return {"X-Api-Key": name, "X-Api-Secret": secret}


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _call(method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    """A JSON-RPC request as a raw client would send it."""
    return {"jsonrpc": "2.0", "id": 1, "method": method} | ({"params": params} if params is not None else {})


RAW_HEADERS = {"Accept": "application/json, text/event-stream"}

ALICE_AS = {"api-key": _key("dk_alice", "alice-secret"), "bearer-token": _bearer("alice-token")}
BOB_AS = {"api-key": _key("dk_bob", "bob-secret"), "bearer-token": _bearer("bob-token")}


# ============ Tools ============


@pytest.mark.asyncio
async def test_tools_are_listed_with_descriptions_and_read_only_hints(app: FastAPI) -> None:
    async with _agent(app, ALICE_AS["api-key"]) as agent:
        tools = {tool.name: tool for tool in (await agent.list_tools()).tools}

    assert set(tools) == {TOOL_GET_CURRENT_USER, TOOL_LIST_API_KEYS} == {"get_current_user", "list_api_keys"}
    assert tools["get_current_user"].description == "Return the account the caller is authenticated as."
    assert tools["list_api_keys"].description == "List the caller's API keys. Secrets are never included."
    for tool in tools.values():
        assert tool.annotations is not None and tool.annotations.read_only_hint is True, tool.name
        # Neither takes input: there is no argument through which a caller could name a user.
        assert tool.input_schema.get("properties", {}) == {}, tool.name
    # Agents are told which fields to expect, and that the optional ones may be missing.
    user = tools["get_current_user"].output_schema
    assert set(user["properties"]) == {"id", "username", "email", "wallet_address", "is_active", "created_at"}
    assert set(user["required"]) == {"id", "username", "is_active"}
    assert set(tools["list_api_keys"].output_schema["properties"]) == {"api_keys"}


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["api-key", "bearer-token"])
async def test_tools_act_for_the_authenticated_user(app: FastAPI, how: str) -> None:
    for caller, credentials, other in ((ALICE, ALICE_AS[how], BOB), (BOB, BOB_AS[how], ALICE)):
        async with _agent(app, credentials) as agent:
            result = await agent.call_tool(TOOL_GET_CURRENT_USER, {})

            assert not result.is_error
            assert result.structured_content["id"] == str(caller.id)
            assert result.structured_content["username"] == caller.username

            # An argument naming another user is never obeyed: the tools take no input, so
            # the call is refused. The refusal quotes the argument back and says nothing else.
            for arguments in ({"user_id": str(other.id)}, {"id": str(other.id)}, {"username": other.username}):
                for tool in (TOOL_GET_CURRENT_USER, TOOL_LIST_API_KEYS):
                    named = await agent.call_tool(tool, arguments)
                    assert named.is_error, f"{tool} accepted an argument that names a user"
                    assert named.structured_content is None


@pytest.mark.asyncio
async def test_concurrent_callers_never_get_each_others_account(
    app: FastAPI, service: FakeAuthService, monkeypatch: pytest.MonkeyPatch
) -> None:
    # One server answers everybody, so the caller must come from the request and nothing shared.
    # Listing waits until every call is in flight: they overlap for certain.
    in_flight = asyncio.Barrier(40)
    list_api_keys = service.list_api_keys

    async def overlapping(user_id: uuid.UUID) -> list[ApiKey]:
        await in_flight.wait()
        return await list_api_keys(user_id)

    monkeypatch.setattr(service, "list_api_keys", overlapping)
    alice, bob = ALICE_AS["api-key"], BOB_AS["bearer-token"]
    call = _call("tools/call", {"name": TOOL_LIST_API_KEYS, "arguments": {}})

    async with _http(app, RAW_HEADERS) as http, asyncio.timeout(10):
        answers = await asyncio.gather(*(http.post(MCP_PATH, json=call, headers=h) for h in [alice, bob] * 20))

    names = [[key["name"] for key in a.json()["result"]["structuredContent"]["api_keys"]] for a in answers]
    assert names == [["ci", "laptop"], []] * 20


@pytest.mark.asyncio
async def test_get_current_user_describes_the_account_and_leaves_out_what_has_no_value(app: FastAPI) -> None:
    async with _agent(app, ALICE_AS["api-key"]) as agent:
        alice = (await agent.call_tool(TOOL_GET_CURRENT_USER, {})).structured_content
    async with _agent(app, BOB_AS["api-key"]) as agent:
        bob = (await agent.call_tool(TOOL_GET_CURRENT_USER, {})).structured_content

    # Alice has no wallet: the field is absent, not null.
    assert alice == {
        "id": str(ALICE.id),
        "username": "alice",
        "email": "alice@example.com",
        "is_active": True,
        "created_at": "2026-01-02T03:04:05Z",
    }
    assert bob["wallet_address"] == "0x" + "b" * 40


@pytest.mark.asyncio
async def test_list_api_keys_lists_the_callers_keys_without_secrets(app: FastAPI) -> None:
    async with _agent(app, ALICE_AS["bearer-token"]) as agent:
        result = await agent.call_tool(TOOL_LIST_API_KEYS, {})

    assert not result.is_error
    assert result.structured_content == {
        "api_keys": [
            {
                "id": str(ALICE_KEYS[0].id),
                "name": "ci",
                "key": "dk_alice",
                "is_active": True,
                "expires_at": "2026-02-01T03:04:05Z",
                "last_used_at": "2026-01-02T04:04:05Z",
                "created_at": "2026-01-02T03:04:05Z",
            },
            # Never expires and was never used: both fields are absent, not null.
            {
                "id": str(ALICE_KEYS[1].id),
                "name": "laptop",
                "key": "dk_alice_laptop",
                "is_active": False,
                "created_at": "2026-01-02T03:04:05Z",
            },
        ]
    }


@pytest.mark.asyncio
async def test_list_api_keys_of_a_user_without_keys_is_an_empty_list(app: FastAPI) -> None:
    async with _agent(app, BOB_AS["api-key"]) as agent:
        result = await agent.call_tool(TOOL_LIST_API_KEYS, {})

    assert result.structured_content == {"api_keys": []}


@pytest.mark.asyncio
async def test_results_never_carry_secrets(app: FastAPI) -> None:
    async with _agent(app, ALICE_AS["api-key"]) as agent:
        answers = [
            (await agent.call_tool(tool, {})).model_dump_json() for tool in (TOOL_GET_CURRENT_USER, TOOL_LIST_API_KEYS)
        ]

    for answer in answers:
        for forbidden in ("bcrypt-hash", "totp-secret", "alice-secret", "secret_hash", "hashed_password", "totp"):
            assert forbidden not in answer


@pytest.mark.asyncio
async def test_tool_failure_does_not_leak_the_cause(app: FastAPI, service: FakeAuthService) -> None:
    service.list_error = RuntimeError("asyncpg: connection refused (10.0.0.5:5432)")

    async with _agent(app, ALICE_AS["api-key"]) as agent:
        result = await agent.call_tool(TOOL_LIST_API_KEYS, {})

    answer = result.model_dump_json()
    assert result.is_error
    assert "The request could not be completed; try again later" in answer
    for leaked in ("asyncpg", "10.0.0.5", "connection refused", "RuntimeError"):
        assert leaked not in answer


@pytest.mark.asyncio
async def test_a_tool_that_panics_fails_its_own_call_only(app: FastAPI, service: FakeAuthService) -> None:
    # Neither an Exception nor a cancellation, like a panic in a Rust extension. One task group
    # runs the requests of everybody: escaping into it would take the endpoint down for good.
    class Panic(BaseException):
        pass

    call = _call("tools/call", {"name": TOOL_LIST_API_KEYS, "arguments": {}})
    async with _http(app, ALICE_AS["api-key"] | RAW_HEADERS) as http:
        service.list_error = Panic("secret detail")
        panicked = await http.post(MCP_PATH, json=call)
        service.list_error = None
        after = await http.post(MCP_PATH, json=call)

    assert panicked.json()["result"]["isError"] is True
    assert panicked.json()["result"]["content"][0]["text"] == "The request could not be completed; try again later"
    assert after.json()["result"]["isError"] is False


# ============ Tracing ============


@pytest.mark.asyncio
async def test_tool_call_is_a_span_inside_the_trace_of_its_http_request(
    app: FastAPI, spans: InMemorySpanExporter
) -> None:
    async with _agent(app, ALICE_AS["api-key"]) as agent:
        spans.clear()
        await agent.call_tool(TOOL_GET_CURRENT_USER, {})

    finished = spans.get_finished_spans()
    (tool,) = (span for span in finished if span.name == f"tools/call {TOOL_GET_CURRENT_USER}")
    (client_call,) = (span for span in finished if span.name == f"MCP send tools/call {TOOL_GET_CURRENT_USER}")
    requests = {span.context.span_id: span for span in finished if span.name == f"POST {MCP_PATH}"}
    # The tool call is a child of the HTTP request that carried it: one request, one
    # trace, and the log records of the call point at it.
    request = requests[tool.parent.span_id]
    assert tool.context.trace_id == request.context.trace_id
    assert tool.attributes["gen_ai.tool.name"] == TOOL_GET_CURRENT_USER
    # The SDK's client opens a trace of its own and names it in the message's `_meta`;
    # it must not pull the tool call out of the request's trace.
    assert client_call.context.trace_id != request.context.trace_id


@pytest.mark.asyncio
async def test_unexpected_failure_is_recorded_on_the_span_of_its_request(
    app: FastAPI, service: FakeAuthService, spans: InMemorySpanExporter
) -> None:
    service.storage_error = ConnectionError("redis: connection refused (10.0.0.5)")

    async with _http(app, ALICE_AS["api-key"] | RAW_HEADERS) as http:
        await http.post(MCP_PATH, json=_call("tools/list"))

    (request,) = (span for span in spans.get_finished_spans() if span.name == f"POST {MCP_PATH}")
    (event,) = request.events
    assert request.status.status_code is StatusCode.ERROR
    assert event.attributes["exception.type"] == "ConnectionError"
    # The type and where it was raised, never the message.
    assert "10.0.0.5" not in request.to_json()


# ============ What a raw JSON-RPC client sees ============


@pytest.mark.asyncio
async def test_each_post_is_a_complete_exchange_answered_with_json(app: FastAPI) -> None:
    # Stateless: no initialize handshake and no session ID are needed, so any worker can serve any request.
    async with _http(app, ALICE_AS["api-key"] | RAW_HEADERS) as http:
        listed = await http.post(MCP_PATH, json=_call("tools/list"))
        called = await http.post(MCP_PATH, json=_call("tools/call", {"name": "get_current_user", "arguments": {}}))
        notified = await http.post(MCP_PATH, json={"jsonrpc": "2.0", "method": "notifications/initialized"})

    assert listed.status_code == 200
    assert listed.headers["content-type"] == "application/json"
    assert "mcp-session-id" not in listed.headers
    assert [tool["name"] for tool in listed.json()["result"]["tools"]] == ["get_current_user", "list_api_keys"]

    result = called.json()["result"]
    assert called.json()["id"] == 1
    assert result["isError"] is False
    # The typed result is in structuredContent; content carries the same JSON as text.
    assert result["structuredContent"]["id"] == str(ALICE.id)
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]

    assert (notified.status_code, notified.content) == (202, b"")


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["GET", "PUT", "DELETE"])
@pytest.mark.parametrize("credentials", [{}, ALICE_AS["api-key"]], ids=["anonymous", "authenticated"])
async def test_only_post_is_served(
    app: FastAPI, method: str, credentials: dict[str, str], error_body: ErrorBody
) -> None:
    async with _http(app, credentials | RAW_HEADERS) as http:
        response = await http.request(method, MCP_PATH)

    assert response.status_code == 405
    assert response.headers["Allow"] == "POST"
    assert response.json()["error"]["message"] == "Method Not Allowed"


@pytest.mark.asyncio
async def test_no_request_can_hold_a_stream_open(app: FastAPI) -> None:
    # subscriptions/listen answers with a stream that lasts until the client leaves, and a request
    # keeps its database session until it is answered: a few dozen would use up the pool.
    version = "2026-07-28"
    meta = {
        "io.modelcontextprotocol/protocolVersion": version,
        "io.modelcontextprotocol/clientCapabilities": {},
        "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"},
    }
    listen = _call("subscriptions/listen", {"_meta": meta, "notifications": {"toolsListChanged": True}})
    headers = {"MCP-Protocol-Version": version, "Mcp-Method": "subscriptions/listen"}
    async with _http(app, ALICE_AS["api-key"] | RAW_HEADERS) as http, asyncio.timeout(5):
        response = await http.post(MCP_PATH, json=listen, headers=headers)
    async with _agent(app, ALICE_AS["api-key"]) as agent:
        capabilities = agent.server_capabilities

    assert response.headers["content-type"] == "application/json"
    assert response.json()["error"]["message"] == "Method not found"
    # Clients are not invited to subscribe either.
    assert capabilities.tools is not None and not capabilities.tools.list_changed


@pytest.mark.asyncio
async def test_endpoint_is_served_under_the_public_host_name_and_to_browsers_cors_lets_in(app: FastAPI) -> None:
    # FastMCP's own Host / Origin guard is for servers on localhost. Behind a proxy it would refuse every
    # request; which origins may write is decided by CrossOriginProtectionMiddleware for all routes alike.
    headers = {"Host": "api.example.com", "Origin": "https://app.example.com"}
    async with _http(app, ALICE_AS["api-key"] | RAW_HEADERS | headers) as http:
        response = await http.post(MCP_PATH, json=_call("tools/list"))

    assert response.status_code == 200


def test_the_service_serves_the_endpoint_it_documents() -> None:
    # The operation in the OpenAPI definition is written by hand, so it proves nothing about the route.
    served = {context.path for context in iter_route_contexts(auth_app.routes)}

    assert MCP_PATH in served
    assert MCP_PATH in auth_app.openapi()["paths"]


# ============ Authentication ============


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({}, id="no-credentials"),
        pytest.param(_bearer("not-a-token"), id="invalid-token"),
        # What a browser holds after a login was never granted to an agent: it opens
        # nothing here, as a bearer token or as a cookie, and so does a granted token in a cookie.
        pytest.param(_bearer("alice-session"), id="session-token"),
        pytest.param({"Cookie": f"{ACCESS_TOKEN_COOKIE_NAME}=alice-session"}, id="session-cookie"),
        pytest.param({"Cookie": f"{ACCESS_TOKEN_COOKIE_NAME}=alice-token"}, id="granted-token-in-a-cookie"),
        pytest.param({"Authorization": "MCP alice-token"}, id="not-a-bearer-scheme"),
        pytest.param(_key("dk_alice", "wrong"), id="wrong-api-secret"),
        pytest.param(_key("dk_nobody", "alice-secret"), id="unknown-api-key"),
        pytest.param({"X-Api-Key": "dk_alice"}, id="api-key-without-its-secret"),
        # A request that names an API key is judged on that key alone: a valid
        # token alongside must not rescue it.
        pytest.param(_key("dk_alice", "wrong") | _bearer("alice-token"), id="wrong-api-secret-with-a-valid-token"),
        pytest.param(
            {"X-Api-Key": "dk_alice"} | _bearer("alice-token"), id="api-key-without-secret-with-a-valid-token"
        ),
    ],
)
async def test_credential_problems_are_401(app: FastAPI, headers: dict[str, str]) -> None:
    async with _http(app, headers | RAW_HEADERS) as http:
        response = await http.post(MCP_PATH, json=_call("tools/call", {"name": "get_current_user", "arguments": {}}))

    assert response.status_code == 401
    error = response.json()["error"]
    assert (error["code"], error["status"], error["details"][0]["reason"]) == (
        401,
        "UNAUTHENTICATED",
        "UNAUTHENTICATED",
    )
    assert str(ALICE.id) not in response.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "credentials", [ALICE_AS["api-key"], ALICE_AS["bearer-token"]], ids=["api-key", "bearer-token"]
)
async def test_storage_failure_while_authenticating_is_a_server_error_not_a_401(
    app: FastAPI, service: FakeAuthService, credentials: dict[str, str], error_body: ErrorBody
) -> None:
    service.storage_error = ConnectionError("redis: connection refused")

    async with _http(app, credentials | RAW_HEADERS) as http:
        response = await http.post(MCP_PATH, json=_call("tools/list"))

    assert response.status_code == 500
    assert response.json() == error_body(500, "INTERNAL", "INTERNAL_ERROR", "Internal server error")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("headers", "challenge", "message"),
    [
        # No credentials at all: say where to get some, and nothing else.
        pytest.param({}, f"Bearer {CHALLENGE}", "missing access token", id="no-credentials"),
        pytest.param(
            _bearer("not-a-token"),
            f'Bearer error="invalid_token", {CHALLENGE}',
            "invalid or expired access token",
            id="refused-token",
        ),
        # A request that named an API key is not about OAuth: no challenge.
        pytest.param(_key("dk_alice", "wrong"), None, "Invalid API secret", id="wrong-api-secret"),
    ],
)
async def test_401_tells_a_client_where_to_get_a_token(
    app: FastAPI, error_body: ErrorBody, headers: dict[str, str], challenge: str | None, message: str
) -> None:
    async with _http(app, headers | RAW_HEADERS) as http:
        response = await http.post(MCP_PATH, json=_call("tools/list"))

    assert response.status_code == 401
    assert response.json() == error_body(401, "UNAUTHENTICATED", "UNAUTHENTICATED", message)
    assert response.headers.get("WWW-Authenticate") == challenge


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["api-key", "bearer-token"])
async def test_the_database_session_of_a_request_stays_open_until_its_tool_is_done(
    service: FakeAuthService, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    # The other tests pass services of their own; this one goes through those the application opens.
    events: list[str] = []
    session = object()
    list_api_keys = service.list_api_keys

    async def get_db() -> AsyncIterator[object]:
        events.append("open")
        yield session
        events.append("close")

    def get_auth_service(db: object) -> FakeAuthService:
        assert db is session
        return service

    async def listing(user_id: uuid.UUID) -> list[ApiKey]:
        events.append("list")
        return await list_api_keys(user_id)

    monkeypatch.setattr(mcp_auth, "get_db", get_db)
    monkeypatch.setattr(mcp_auth, "get_auth_service", get_auth_service)
    monkeypatch.setattr(mcp_auth, "get_oauth_config", lambda: FakeOAuthService.config)
    monkeypatch.setattr(mcp_auth, "get_oauth_service", lambda auth, config: FakeOAuthService(auth))
    monkeypatch.setattr(service, "list_api_keys", listing)
    app = FastAPI()
    add_mcp(app, oauth_enabled=True)

    async with _http(app, ALICE_AS[how] | RAW_HEADERS) as http:
        response = await http.post(MCP_PATH, json=_call("tools/call", {"name": TOOL_LIST_API_KEYS, "arguments": {}}))

    assert response.json()["result"]["isError"] is False
    assert events == ["open", "list", "close"]


# ============ Switch and rate limit ============


@pytest.mark.parametrize(
    ("mcp_enabled", "oauth_enabled", "expected"),
    [
        (True, True, {MCP_PATH, "/oauth/token"}),
        (True, False, {MCP_PATH}),
        # The authorization server grants access to the endpoint and to nothing else.
        (False, True, set()),
        (False, False, set()),
    ],
)
def test_switches_decide_what_the_service_serves(
    monkeypatch: pytest.MonkeyPatch, mcp_enabled: bool, oauth_enabled: bool, expected: set[str]
) -> None:
    monkeypatch.setattr(auth_settings, "MCP_ENABLED", mcp_enabled)
    monkeypatch.setattr(auth_settings, "MCP_OAUTH_ENABLED", oauth_enabled)

    # The entrypoint itself, run again with these settings.
    app = runpy.run_path("services/auth/main.py")["app"]

    switched = {MCP_PATH, "/oauth/token"}
    assert {context.path for context in iter_route_contexts(app.routes)} & switched == expected
    assert set(app.openapi()["paths"]) & switched == expected


def test_endpoint_is_switched_on_by_default() -> None:
    assert AuthSettings.model_fields["MCP_ENABLED"].default is True
    assert AuthSettings.model_fields["MCP_OAUTH_ENABLED"].default is True


@pytest.mark.asyncio
async def test_without_oauth_the_endpoint_takes_api_keys_only(service: FakeAuthService, error_body: ErrorBody) -> None:
    api_keys_only = _app(service, oauth_enabled=False)

    async with _http(api_keys_only, RAW_HEADERS) as http:
        by_key = await http.post(MCP_PATH, json=_call("tools/list"), headers=ALICE_AS["api-key"])
        by_token = await http.post(MCP_PATH, json=_call("tools/list"), headers=ALICE_AS["bearer-token"])
        metadata = await http.get("/.well-known/oauth-protected-resource/mcp")
        token = await http.post("/oauth/token", data={"grant_type": "authorization_code"})

    assert by_key.status_code == 200
    assert by_token.status_code == 401
    assert by_token.json() == error_body(401, "UNAUTHENTICATED", "UNAUTHENTICATED", "missing X-Api-Key or X-Api-Secret")
    # Nowhere to send a client: there is no authorization server.
    assert "WWW-Authenticate" not in by_token.headers
    assert (metadata.status_code, token.status_code) == (404, 404)
    assert [path for path in api_keys_only.openapi()["paths"] if "oauth" in path] == []


@pytest.mark.asyncio
async def test_requests_count_against_the_general_rate_limit(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> None:
    counts: Counter[tuple[str, str]] = Counter()

    class Limiter:
        async def allow(self, rule: str, client: str, limit: int, window: timedelta) -> tuple[bool, timedelta]:
            counts[rule, client] += 1
            return counts[rule, client] <= limit, timedelta(seconds=30)

    monkeypatch.setattr(dependencies, "get_rate_limiter", Limiter)
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", True)
    monkeypatch.setattr(settings, "RATE_LIMIT_API_REQUESTS", 2)

    async with _http(app, RAW_HEADERS) as http:
        # Counted before authentication: a flood of bad credentials is limited too.
        statuses = [(await http.post(MCP_PATH, json=_call("tools/list"))).status_code for _ in range(3)]
        limited = await http.post(MCP_PATH, json=_call("tools/list"), headers=ALICE_AS["api-key"])

    assert statuses == [401, 401, 429]
    assert limited.status_code == 429
    assert limited.json()["error"]["details"][0]["reason"] == "RATE_LIMIT_EXCEEDED"
    assert limited.headers["Retry-After"] == "30"
    assert set(counts) == {("api", "127.0.0.1")}
