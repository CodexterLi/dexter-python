"""
Contract tests for what the frontends and the Go backends share with this API:
the /api/v1 prefix, the error body, GET /health and origin-based CSRF protection.
"""

import asyncio
import json
import re
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.routing import APIRoute, iter_route_contexts
from fastapi.testclient import TestClient
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.errors import ErrorReason, Status, reason_for_http, status_for_http
from app.core.exceptions import APIException, ConflictException, ForbiddenException
from app.core.responses import ok, page_response
from app.core.security.csrf import CrossOriginProtectionMiddleware
from app.http import health as common_routes
from app.http.routing import ContractRoute
from services.auth.api.dependencies import get_auth_service, get_current_active_user
from services.auth.api.mcp import MCP_PATH
from services.auth.main import app
from services.auth.security import JWKS_PATH
from services.auth.services.oauth import (
    AUTHORIZE_PATH,
    RESOURCE_METADATA_PATH,
    RESOURCE_PATH,
    SERVER_METADATA_PATH,
    TOKEN_PATH,
)

ErrorBody = Callable[[int, str, str, str], dict[str, Any]]

TRUSTED_ORIGIN = "https://app.example.com"
UNTRUSTED_ORIGIN = "https://evil.example.net"


@pytest.fixture
def client() -> Iterator[TestClient]:
    # No `with` block, so the lifespan (database / Redis startup) is not run; the auth
    # service is replaced because building the real one opens a database session.
    app.dependency_overrides[get_auth_service] = object
    try:
        yield TestClient(app, raise_server_exceptions=False)
    finally:
        app.dependency_overrides.pop(get_auth_service)


# ============ Route layout ============


# The OAuth authorization server of the MCP endpoint: its paths are fixed by RFC 8414 and
# RFC 9728, or published in those documents.
OAUTH_PATHS = {
    SERVER_METADATA_PATH,
    RESOURCE_METADATA_PATH,
    RESOURCE_METADATA_PATH + RESOURCE_PATH,
    AUTHORIZE_PATH,
    TOKEN_PATH,
}


def test_business_routes_live_under_api_v1() -> None:
    paths = set(app.openapi()["paths"])

    assert "/health" in paths
    assert "/api/v1/auth/login" in paths
    assert "/api/v1/auth/refresh" in paths
    # Only the paths other systems look up by convention sit outside the versioned prefix.
    system = {"/health", JWKS_PATH, MCP_PATH, *OAUTH_PATHS}
    unversioned = sorted(path for path in paths if path not in system and not path.startswith("/api/v1/"))
    assert unversioned == [], f"routes outside /api/v1: {unversioned}"


# ============ Error body ============


def test_unknown_route_uses_error_body(client: TestClient, error_body: ErrorBody) -> None:
    response = client.get("/api/v1/does-not-exist")

    assert response.status_code == 404
    assert response.json() == error_body(404, "NOT_FOUND", "NOT_FOUND", "Not Found")


def test_unauthenticated_request_uses_error_body(client: TestClient, error_body: ErrorBody) -> None:
    response = client.get("/api/v1/auth/me")

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.json() == error_body(
        401, "UNAUTHENTICATED", "UNAUTHENTICATED", "Invalid authentication credentials"
    )


def test_error_with_an_http_status_outside_the_model_keeps_it_and_derives_the_rest(
    client: TestClient, error_body: ErrorBody
) -> None:
    # The framework's own 405: the real HTTP status stays in `code`, the canonical
    # status falls back by class of status, the reason comes from the status phrase.
    response = client.get("/api/v1/auth/login")

    assert response.status_code == 405
    assert response.json() == error_body(405, "INVALID_ARGUMENT", "METHOD_NOT_ALLOWED", "Method Not Allowed")


def test_validation_error_is_a_bad_request_naming_the_fields(client: TestClient) -> None:
    # Same answer as the Go backends: 400 with the generic bad-request code and the
    # offending fields in `message` (not FastAPI's default 422).
    response = client.post("/api/v1/auth/login", json={})

    assert response.status_code == 400
    body = response.json()["error"]
    assert (body["code"], body["status"]) == (400, "INVALID_ARGUMENT")
    assert [info["reason"] for info in body["details"]] == ["INVALID_REQUEST"]
    assert "body.username" in body["message"]
    assert "body.password" in body["message"]


def test_malformed_path_parameter_is_a_bad_request(client: TestClient) -> None:
    app.dependency_overrides[get_current_active_user] = object
    try:
        response = client.delete("/api/v1/api-keys/not-a-uuid")
    finally:
        app.dependency_overrides.pop(get_current_active_user)

    assert response.status_code == 400
    assert response.json()["error"]["details"][0]["reason"] == "INVALID_REQUEST"


def test_openapi_documents_validation_failures_as_400_with_the_error_body() -> None:
    # FastAPI would document 422 + HTTPValidationError, which this API never returns.
    schema = app.openapi()

    documented = {
        status
        for path_item in schema["paths"].values()
        for operation in path_item.values()
        for status in operation.get("responses", {})
    }
    assert "422" not in documented
    login = schema["paths"]["/api/v1/auth/login"]["post"]["responses"]
    assert login["400"]["content"]["application/json"]["schema"] == {"$ref": "#/components/schemas/ErrorResponse"}
    schemas = schema["components"]["schemas"]
    assert "HTTPValidationError" not in schemas
    assert schemas["ErrorResponse"]["properties"]["error"] == {"$ref": "#/components/schemas/ErrorDetail"}
    assert schemas["ErrorDetail"]["required"] == ["code", "message", "status", "details"]
    assert schemas["ErrorDetail"]["properties"]["details"]["items"] == {"$ref": "#/components/schemas/ErrorInfo"}
    assert schemas["ErrorInfo"]["required"] == ["@type", "reason", "domain"]


def test_api_exception_is_answered_with_its_reason_and_message(error_body: ErrorBody) -> None:
    probe = FastAPI()
    probe.add_exception_handler(APIException, app.exception_handlers[APIException])

    @probe.get("/conflict")
    async def conflict() -> None:
        raise ConflictException("Username already exists")

    @probe.get("/inactive")
    async def inactive() -> None:
        # A more specific reason keeps the status of its class of error; the message says the rest.
        raise ForbiddenException("User is inactive; contact support", reason=ErrorReason.USER_INACTIVE)

    client = TestClient(probe)

    conflict_response, inactive_response = client.get("/conflict"), client.get("/inactive")
    assert conflict_response.status_code == 409
    assert conflict_response.json() == error_body(409, "ALREADY_EXISTS", "ALREADY_EXISTS", "Username already exists")
    assert inactive_response.status_code == 403
    assert inactive_response.json() == error_body(
        403, "PERMISSION_DENIED", "USER_INACTIVE", "User is inactive; contact support"
    )


# ============ Error model ============


def test_reasons_are_upper_snake_case_and_unique() -> None:
    # A reason is part of the API: clients branch and key translations on it.
    names = [reason.value for reason in ErrorReason]

    for reason in ErrorReason:
        assert re.fullmatch(r"[A-Z][A-Z0-9]*(_[A-Z0-9]+)*", reason.value), reason
        assert reason.name == reason.value, f"{reason.name} is spelled differently on the wire"
    assert len(set(names)) == len(names)
    # An enum silently turns a second member with the same value into an alias of the first.
    assert len(ErrorReason.__members__) == len(names), "two reasons share one name on the wire"


def test_every_reason_has_a_status_and_the_http_status_follows_from_it() -> None:
    http_by_status = {
        "INVALID_ARGUMENT": 400,
        "UNAUTHENTICATED": 401,
        "PERMISSION_DENIED": 403,
        "NOT_FOUND": 404,
        "ALREADY_EXISTS": 409,
        "RESOURCE_EXHAUSTED": 429,
        "INTERNAL": 500,
        "UNIMPLEMENTED": 501,
        "UNAVAILABLE": 503,
        "DEADLINE_EXCEEDED": 504,
    }

    assert {status.value: status.http_status for status in Status} == http_by_status
    for reason in ErrorReason:
        assert reason.http_status == http_by_status[reason.status.value]
    # The reasons this backend adds, with the canonical status each is answered with.
    # dexter-go answers the same names with the same status.  # scaffold-only
    assert {reason.value: reason.status.value for reason in ErrorReason if reason.value not in http_by_status} == {
        "INVALID_REQUEST": "INVALID_ARGUMENT",
        "RATE_LIMIT_EXCEEDED": "RESOURCE_EXHAUSTED",
        "INTERNAL_ERROR": "INTERNAL",
        "USER_INACTIVE": "PERMISSION_DENIED",
        "INVALID_CREDENTIALS": "UNAUTHENTICATED",
        "INVALID_TOKEN": "UNAUTHENTICATED",
    }


@pytest.mark.parametrize(
    ("http_status", "status", "reason"),
    [
        (400, "INVALID_ARGUMENT", "INVALID_REQUEST"),
        (401, "UNAUTHENTICATED", "UNAUTHENTICATED"),
        (403, "PERMISSION_DENIED", "PERMISSION_DENIED"),
        (404, "NOT_FOUND", "NOT_FOUND"),
        (409, "ALREADY_EXISTS", "ALREADY_EXISTS"),
        (429, "RESOURCE_EXHAUSTED", "RATE_LIMIT_EXCEEDED"),
        (500, "INTERNAL", "INTERNAL_ERROR"),
        # Google's HTTP mapping where it has an entry.
        (501, "UNIMPLEMENTED", "NOT_IMPLEMENTED"),
        (503, "UNAVAILABLE", "SERVICE_UNAVAILABLE"),
        (504, "DEADLINE_EXCEEDED", "GATEWAY_TIMEOUT"),
        # Anything else by class of status, named after the status phrase.
        (405, "INVALID_ARGUMENT", "METHOD_NOT_ALLOWED"),
        (413, "INVALID_ARGUMENT", "CONTENT_TOO_LARGE"),
        (422, "INVALID_ARGUMENT", "UNPROCESSABLE_CONTENT"),
        (502, "INTERNAL", "BAD_GATEWAY"),
        (599, "INTERNAL", "HTTP_599"),
    ],
)
def test_error_that_only_has_an_http_status(http_status: int, status: str, reason: str, error_body: ErrorBody) -> None:
    assert (status_for_http(http_status).value, reason_for_http(http_status)) == (status, reason)

    probe = FastAPI()
    probe.add_exception_handler(StarletteHTTPException, app.exception_handlers[StarletteHTTPException])

    @probe.get("/")
    async def fail() -> None:
        raise HTTPException(status_code=http_status, detail="Something specific")

    response = TestClient(probe).get("/")

    assert response.status_code == http_status
    assert response.json() == error_body(http_status, status, reason, "Something specific")


def test_unexpected_error_does_not_leak_internals(client: TestClient, error_body: ErrorBody) -> None:
    def explode() -> None:
        raise RuntimeError("connection to db failed: password=hunter2")

    app.dependency_overrides[get_current_active_user] = explode
    try:
        response = client.get("/api/v1/auth/me")
    finally:
        app.dependency_overrides.pop(get_current_active_user)

    assert response.status_code == 500
    assert response.json() == error_body(500, "INTERNAL", "INTERNAL_ERROR", "Internal server error")
    assert "hunter2" not in response.text


# ============ Health ============


def _fake_probe(result: bool):
    async def probe() -> bool:
        return result

    return probe


@pytest.mark.parametrize(
    ("db_ok", "redis_ok", "expected_status", "expected_body"),
    [
        (True, True, 200, {"status": "ok", "checks": {"db": True, "redis": True}}),
        (True, False, 503, {"status": "degraded", "checks": {"db": True, "redis": False}}),
        (False, False, 503, {"status": "degraded", "checks": {"db": False, "redis": False}}),
    ],
)
def test_health_reports_each_dependency(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    db_ok: bool,
    redis_ok: bool,
    expected_status: int,
    expected_body: dict,
) -> None:
    monkeypatch.setattr(common_routes, "check_db_health", _fake_probe(db_ok))
    monkeypatch.setattr(common_routes, "check_redis_health", _fake_probe(redis_ok))

    response = client.get("/health")

    assert response.status_code == expected_status
    assert response.json() == expected_body


def test_health_bounds_a_hung_dependency(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    async def hung() -> bool:
        await asyncio.Event().wait()
        return True

    monkeypatch.setattr(common_routes, "HEALTH_CHECK_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(common_routes, "check_db_health", hung)
    monkeypatch.setattr(common_routes, "check_redis_health", _fake_probe(True))

    response = client.get("/health")

    assert response.status_code == 503
    assert response.json() == {"status": "degraded", "checks": {"db": False, "redis": True}}


# ============ CSRF ============


def _protected_client(trusted_origins: list[str]) -> TestClient:
    probe = FastAPI()
    probe.add_middleware(CrossOriginProtectionMiddleware, trusted_origins=trusted_origins)

    @probe.api_route("/resource", methods=["GET", "POST", "DELETE"])
    async def resource() -> dict[str, bool]:
        return {"ok": True}

    return TestClient(probe, base_url="https://api.example.com")


@pytest.mark.parametrize(
    ("method", "headers", "expected_status"),
    [
        pytest.param("GET", {"Sec-Fetch-Site": "cross-site", "Origin": UNTRUSTED_ORIGIN}, 200, id="safe-method"),
        pytest.param("POST", {}, 200, id="non-browser-client"),
        pytest.param("POST", {"Sec-Fetch-Site": "same-origin"}, 200, id="same-origin"),
        pytest.param("POST", {"Sec-Fetch-Site": "none"}, 200, id="user-initiated"),
        pytest.param("POST", {"Sec-Fetch-Site": "cross-site", "Origin": TRUSTED_ORIGIN}, 200, id="trusted-origin"),
        pytest.param("POST", {"Sec-Fetch-Site": "cross-site", "Origin": UNTRUSTED_ORIGIN}, 403, id="untrusted-origin"),
        pytest.param(
            "DELETE",
            {"Sec-Fetch-Site": "same-site", "Origin": "https://other.example.com"},
            403,
            id="untrusted-sibling",
        ),
        pytest.param("POST", {"Origin": "https://api.example.com"}, 200, id="origin-matches-host-without-metadata"),
        pytest.param("POST", {"Origin": UNTRUSTED_ORIGIN}, 403, id="origin-mismatch-without-metadata"),
        pytest.param(
            "POST",
            {"Sec-Fetch-Site": "cross-site", "Origin": UNTRUSTED_ORIGIN, "X-CSRF-Token": "anything"},
            403,
            id="csrf-token-header-is-ignored",
        ),
    ],
)
def test_cross_origin_protection(
    method: str, headers: dict[str, str], expected_status: int, error_body: ErrorBody
) -> None:
    response = _protected_client([TRUSTED_ORIGIN]).request(method, "/resource", headers=headers)

    assert response.status_code == expected_status
    if expected_status == 403:
        assert response.json() == error_body(
            403, "PERMISSION_DENIED", "PERMISSION_DENIED", "Cross-origin request rejected"
        )


def test_cors_wildcard_does_not_trust_cross_origin_writes() -> None:
    response = _protected_client(["*"]).post(
        "/resource", headers={"Sec-Fetch-Site": "cross-site", "Origin": UNTRUSTED_ORIGIN}
    )

    assert response.status_code == 403


@pytest.mark.parametrize("origin", ["app.example.com", "https://app.example.com/login", "https://app.example.com/"])
def test_malformed_trusted_origin_fails_at_startup(origin: str) -> None:
    with pytest.raises(ValueError, match="Invalid trusted origin"):
        CrossOriginProtectionMiddleware(app, trusted_origins=[origin])


def test_app_rejects_cross_origin_write_before_authentication(client: TestClient) -> None:
    response = client.post("/api/v1/auth/logout", headers={"Sec-Fetch-Site": "cross-site", "Origin": UNTRUSTED_ORIGIN})

    # The CSRF check answers before the route is reached, so the logout never runs.
    assert response.status_code == 403
    assert response.json()["error"]["status"] == "PERMISSION_DENIED"


# ============ Fields without a value are omitted, never null ============


def test_every_documented_route_omits_fields_without_a_value() -> None:
    checked = set()
    for context in iter_route_contexts(app.routes):
        if not isinstance(context.route, APIRoute) or not context.include_in_schema:
            continue
        assert isinstance(context.route, ContractRoute), context.path
        assert context.route.response_model_exclude_none, context.path
        checked.update((context.path_format, method.lower()) for method in context.route.methods)

    documented = {(path, method) for path, item in app.openapi()["paths"].items() for method in item}
    # app.mcp() answers this one with JSON-RPC: it is no route of ours (see tests/test_mcp.py).
    assert checked == documented - {(MCP_PATH, "post")}


def test_response_helpers_omit_fields_without_a_value() -> None:
    body = json.loads(ok({"id": "a", "expires_at": None, "owner": {"name": "x", "email": None}}).body)
    page = json.loads(page_response([{"id": "a", "expires_at": None}], total=1, page=1, page_size=20).body)

    assert body == {"id": "a", "owner": {"name": "x"}}
    assert page["list"] == [{"id": "a"}]


def test_openapi_documents_optional_response_fields_as_absent_not_null() -> None:
    schemas = app.openapi()["components"]["schemas"]

    for name in ("ApiKeyResponse", "CreateApiKeyResponse"):
        expires_at = schemas[name]["properties"]["expires_at"]
        assert expires_at["type"] == "string"
        assert "anyOf" not in expires_at
        assert "expires_at" not in schemas[name]["required"]
    # Request bodies are untouched: a client may still send null for an optional field.
    assert {"type": "null"} in schemas["CreateApiKeyRequest"]["properties"]["expires_in"]["anyOf"]
