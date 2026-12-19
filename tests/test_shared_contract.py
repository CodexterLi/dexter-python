"""
Checks this backend against docs/api/contract.yaml: the part of the API the
frontends rely on and that must not change by accident. A backend that passes
these tests agrees with the contract on the paths, the error and health bodies,
the error model and its generic reasons, the cookie names, the request ID and
trace headers, how validation failures are answered, the pagination envelope and
where optional features live; on tokens: how they are signed, what they carry, and
that the contract's test tokens verify here; and on the message a wallet signs to log in.
"""

# scaffold-only:begin
# docs/api/contract.yaml is identical in dexter-full, dexter-go and dexter-python
# (`make contract-check` compares the copies), so a backend that passes these tests
# agrees with the others, and a token issued by one backend verifies in another.
# scaffold-only:end
import base64
import json
import re
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import jwt
import pytest
import yaml
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config.settings import settings
from app.core.errors import (
    ERROR_DOMAIN,
    ERROR_INFO_TYPE,
    SHARED_REASONS,
    ErrorReason,
    reason_for_http,
    status_for_http,
)
from app.core.exceptions import register_exception_handlers
from app.core.request_id import REQUEST_ID_HEADER
from app.core.responses import page_response
from app.core.security.jwt import (
    ALGORITHM,
    CLAIM_EXPIRES_AT,
    CLAIM_ISSUED_AT,
    CLAIM_ISSUER,
    CLAIM_SESSION_ID,
    CLAIM_SUBJECT,
    CLAIM_TOKEN_ID,
    CLAIM_TOKEN_TYPE,
    JWKS_PATH,
    TOKEN_TYPE_ACCESS,
    TOKEN_TYPE_REFRESH,
    TokenVerifier,
)
from app.core.security.token_keys import generate_private_key, key_id
from app.core.tracing import TRACE_HEADER
from app.http import dependencies
from app.http import health as common_routes
from app.http.dependencies import PageParams, PageParamsDep
from app.http.docs import ERROR_SCHEMAS
from services.auth.api.dependencies import get_auth_service
from services.auth.api.mcp import MCP_PATH
from services.auth.api.routes.router import API_PREFIX
from services.auth.main import app
from services.auth.security import TOKEN_TYPE_MCP_ACCESS, TOKEN_TYPE_MCP_REFRESH
from services.auth.security.cookie import ACCESS_TOKEN_COOKIE_NAME, REFRESH_TOKEN_COOKIE_NAME
from services.auth.security.tokens import create_access_token, create_refresh_token, decode_token
from services.auth.security.wallet import SignInMessage, checksum_address, sign_in_nonce, verify_wallet_signature
from services.auth.services import oauth

CONTRACT_PATH = Path(__file__).resolve().parents[1] / "docs" / "api" / "contract.yaml"
CONTRACT: dict[str, Any] = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
SHARED: dict[str, Any] = CONTRACT["x-contract"]

HTTP_METHODS = ("get", "post", "put", "patch", "delete")


@pytest.fixture
def client() -> Iterator[TestClient]:
    # No `with` block, so the lifespan (database / Redis startup) is not run; the auth
    # service is replaced because building the real one opens a database session.
    app.dependency_overrides[get_auth_service] = object
    try:
        yield TestClient(app, raise_server_exceptions=False)
    finally:
        app.dependency_overrides.pop(get_auth_service)


# ============ Schema checking ============


def _resolve(schema: dict[str, Any]) -> dict[str, Any]:
    """Follow a local $ref such as "#/components/schemas/ErrorDetail"."""
    while "$ref" in schema:
        node: Any = CONTRACT
        for part in schema["$ref"].removeprefix("#/").split("/"):
            node = node[part]
        schema = node
    return schema


def _violations(value: Any, schema: dict[str, Any], at: str = "$") -> list[str]:
    """Return how `value` departs from a contract schema.

    Stricter than JSON Schema on purpose: an object may only carry the properties
    the contract declares (or values matching additionalProperties), because an
    extra field in a shared body is a contract change, not an implementation detail.
    """
    schema = _resolve(schema)
    expected = schema.get("type")

    if expected == "object":
        if not isinstance(value, dict):
            return [f"{at}: expected an object, got {type(value).__name__}"]
        problems = [
            f"{at}: missing required property {name!r}" for name in schema.get("required", []) if name not in value
        ]
        properties = schema.get("properties", {})
        extra = schema.get("additionalProperties")
        for name, item in value.items():
            if name in properties:
                problems += _violations(item, properties[name], f"{at}.{name}")
            elif isinstance(extra, dict):
                problems += _violations(item, extra, f"{at}.{name}")
            else:
                problems.append(f"{at}: property {name!r} is not in the contract")
        return problems

    if expected == "array":
        if not isinstance(value, list):
            return [f"{at}: expected an array, got {type(value).__name__}"]
        items = schema.get("items") or {}
        return [problem for index, item in enumerate(value) for problem in _violations(item, items, f"{at}[{index}]")]

    python_types: dict[str, type] = {"string": str, "integer": int, "boolean": bool}
    if expected in python_types:
        # bool is a subclass of int: a JSON true is not an integer.
        wrong_bool = expected == "integer" and isinstance(value, bool)
        if wrong_bool or not isinstance(value, python_types[expected]):
            return [f"{at}: expected {expected}, got {type(value).__name__}"]
    if "enum" in schema and value not in schema["enum"]:
        return [f"{at}: {value!r} is not one of {schema['enum']}"]
    return []


def _schema(name: str) -> dict[str, Any]:
    return CONTRACT["components"]["schemas"][name]


def test_schema_checker_reports_departures() -> None:
    # The checks below are only as good as this helper, so pin its behavior.
    health = _schema("HealthResponse")

    assert _violations({"status": "ok", "checks": {"db": True}}, health) == []
    assert _violations({"status": "down", "checks": {}}, health) == [
        "$.status: 'down' is not one of ['ok', 'degraded']"
    ]
    assert _violations({"status": "ok"}, health) == ["$: missing required property 'checks'"]
    assert _violations({"status": "ok", "checks": {"db": "yes"}}, health) == ["$.checks.db: expected boolean, got str"]
    assert _violations({"status": "ok", "checks": {}, "uptime": 1}, health) == [
        "$: property 'uptime' is not in the contract"
    ]
    info = {"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "NOT_FOUND", "domain": "dexter"}
    error = {"code": 404, "message": "m", "status": "NOT_FOUND", "details": [info]}
    assert _violations({"error": error}, _schema("ErrorResponse")) == []
    assert _violations({"error": error | {"code": True}}, _schema("ErrorResponse")) == [
        "$.error.code: expected integer, got bool"
    ]
    assert _violations({"error": error | {"details": "text"}}, _schema("ErrorResponse")) == [
        "$.error.details: expected an array, got str"
    ]
    assert _violations({"error": error | {"details": [info | {"@type": "other"}]}}, _schema("ErrorResponse")) == [
        "$.error.details[0].@type: 'other' is not one of ['type.googleapis.com/google.rpc.ErrorInfo']"
    ]
    del error["details"]
    assert _violations({"error": error}, _schema("ErrorResponse")) == ["$.error: missing required property 'details'"]


# ============ Paths and constants ============


def test_contract_paths_are_served() -> None:
    served = app.openapi()["paths"]

    missing = [
        f"{method.upper()} {path}"
        for path, operations in CONTRACT["paths"].items()
        for method in HTTP_METHODS
        if method in operations and method not in served.get(path, {})
    ]

    assert missing == [], f"contract operations this backend does not serve: {missing}"


ERRORS: dict[str, Any] = SHARED["errors"]


def test_error_model_matches_contract() -> None:
    assert ERRORS["domain"] == ERROR_DOMAIN
    assert ERRORS["error-info-type"] == ERROR_INFO_TYPE

    # Every reason of the contract is one of ours, with the contract's status and HTTP status...
    for name, expected in ERRORS["reasons"].items():
        reason = ErrorReason(name)
        assert reason in SHARED_REASONS, f"{name} is in the contract but not marked as shared here"
        assert reason.status.value == expected["status"], name
        assert reason.http_status == expected["http"], name
        # ...and it is what an error that only has that HTTP status is answered with.
        assert reason_for_http(expected["http"]) == name
        assert status_for_http(expected["http"]).value == expected["status"]
    # ...and nothing is called shared here that the contract does not list.
    assert {reason.value for reason in SHARED_REASONS} == set(ERRORS["reasons"])


def _assert_error_follows_the_model(response: Any) -> None:
    """Check an error response against the contract's schema and its error model."""
    assert _violations(response.json(), _schema("ErrorResponse")) == []
    body = response.json()["error"]
    assert body["code"] == response.status_code
    assert len(body["details"]) == 1
    info = body["details"][0]
    assert info["@type"] == ERRORS["error-info-type"]
    assert info["domain"] == ERRORS["domain"]
    assert re.fullmatch(r"[A-Z][A-Z0-9_]*", info["reason"])
    shared = ERRORS["reasons"].get(info["reason"])
    if shared is not None:
        assert (body["status"], response.status_code) == (shared["status"], shared["http"])


def test_shared_names_match_constants() -> None:
    assert SHARED["api-prefix"] == API_PREFIX
    assert SHARED["request-id-header"] == REQUEST_ID_HEADER
    assert SHARED["trace-header"] == TRACE_HEADER
    assert SHARED["cookies"]["access-token"] == ACCESS_TOKEN_COOKIE_NAME
    assert SHARED["cookies"]["refresh-token"] == REFRESH_TOKEN_COOKIE_NAME


# ============ Response bodies ============


def _fake_probe(result: bool):
    async def probe() -> bool:
        return result

    return probe


@pytest.mark.parametrize(
    ("redis_ok", "expected_status"),
    [pytest.param(True, 200, id="ok"), pytest.param(False, 503, id="degraded")],
)
def test_health_body_matches_contract(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, redis_ok: bool, expected_status: int
) -> None:
    monkeypatch.setattr(common_routes, "check_db_health", _fake_probe(True))
    monkeypatch.setattr(common_routes, "check_redis_health", _fake_probe(redis_ok))

    response = client.get("/health")

    assert response.status_code == expected_status
    assert str(expected_status) in CONTRACT["paths"]["/health"]["get"]["responses"]
    assert _violations(response.json(), _schema("HealthResponse")) == []


@pytest.mark.parametrize(
    ("method", "path", "kwargs", "expected_status"),
    [
        pytest.param("GET", "/api/v1/does-not-exist", {}, 404, id="unknown-route"),
        pytest.param("GET", "/api/v1/auth/me", {}, 401, id="unauthenticated"),
        pytest.param("POST", "/api/v1/auth/login", {"json": {}}, 400, id="validation-failure"),
        pytest.param(
            "POST",
            "/api/v1/auth/logout",
            {"headers": {"Sec-Fetch-Site": "cross-site", "Origin": "https://evil.example.net"}},
            403,
            id="cross-origin-write",
        ),
    ],
)
def test_error_bodies_match_contract(
    client: TestClient, method: str, path: str, kwargs: dict[str, Any], expected_status: int
) -> None:
    response = client.request(method, path, **kwargs)

    assert response.status_code == expected_status
    _assert_error_follows_the_model(response)
    # Each of these has a shared reason.
    assert response.json()["error"]["details"][0]["reason"] in ERRORS["reasons"]


def test_rate_limited_response_matches_contract(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    class RefusingLimiter:
        async def allow(self, *args: Any) -> tuple[bool, Any]:
            return False, timedelta(seconds=12)

    monkeypatch.setattr(dependencies, "get_rate_limiter", RefusingLimiter)
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", True)

    response = client.get("/api/v1/info")

    assert response.status_code == 429
    _assert_error_follows_the_model(response)
    assert response.json()["error"]["details"][0]["reason"] in ERRORS["reasons"]
    # The seconds to wait, at least 1.
    assert response.headers["Retry-After"] == "12"


def test_responses_carry_the_shared_request_id_header(client: TestClient) -> None:
    response = client.get("/api/v1/does-not-exist")

    assert SHARED["request-id-header"] in response.headers


# ============ Tokens ============

JWT_CONTRACT: dict[str, Any] = SHARED["jwt"]
VECTORS: dict[str, Any] = JWT_CONTRACT["test-vectors"]


def _vector_key() -> Ed25519PublicKey:
    x = VECTORS["jwk"]["x"]
    return Ed25519PublicKey.from_public_bytes(base64.urlsafe_b64decode(x + "=" * (-len(x) % 4)))


def test_token_constants_match_contract() -> None:
    assert JWT_CONTRACT["algorithm"] == ALGORITHM
    assert JWT_CONTRACT["jwks-path"] == JWKS_PATH
    assert JWT_CONTRACT["claims"] == {
        "issuer": CLAIM_ISSUER,
        "subject": CLAIM_SUBJECT,
        "expires-at": CLAIM_EXPIRES_AT,
        "issued-at": CLAIM_ISSUED_AT,
        "token-type": CLAIM_TOKEN_TYPE,
        "session-id": CLAIM_SESSION_ID,
    }
    assert JWT_CONTRACT["refresh-token-id"] == CLAIM_TOKEN_ID
    assert JWT_CONTRACT["token-types"] == {"access": TOKEN_TYPE_ACCESS, "refresh": TOKEN_TYPE_REFRESH}


def test_issued_tokens_carry_the_contract_claims() -> None:
    claims = JWT_CONTRACT["claims"]
    session_id = UUID(VECTORS["session-id"])
    access = create_access_token(VECTORS["subject"], session_id=session_id)
    refresh = create_refresh_token(VECTORS["subject"], session_id=session_id, token_id=VECTORS["refresh-token-id"])

    header = jwt.get_unverified_header(access)
    payload = decode_token(access)

    assert header["alg"] == JWT_CONTRACT["algorithm"]
    assert header["kid"]
    assert set(claims.values()) <= set(payload)
    assert payload[claims["subject"]] == VECTORS["subject"]
    assert payload[claims["session-id"]] == VECTORS["session-id"]
    assert payload[claims["token-type"]] == JWT_CONTRACT["token-types"]["access"]
    # Only refresh tokens carry an ID.
    assert JWT_CONTRACT["refresh-token-id"] not in payload
    assert decode_token(refresh)[JWT_CONTRACT["refresh-token-id"]] == VECTORS["refresh-token-id"]
    assert decode_token(refresh)[claims["session-id"]] == VECTORS["session-id"]


def test_key_id_and_jwk_match_the_contract_vector() -> None:
    # The key ID is derived from the key, so every implementation must derive the same one.
    assert key_id(_vector_key()) == VECTORS["jwk"]["kid"]
    assert TokenVerifier(VECTORS["issuer"], [_vector_key()]).jwks() == {"keys": [VECTORS["jwk"]]}


@pytest.mark.parametrize("vector", VECTORS["tokens"], ids=lambda v: f"{v['signed-by']}-{v['token-type']}")
def test_tokens_of_every_implementation_verify(vector: dict[str, str]) -> None:
    # A token signed by the Go backends must be as good here as one signed in Python.
    claims = JWT_CONTRACT["claims"]

    payload = TokenVerifier(VECTORS["issuer"], [_vector_key()]).verify(vector["token"])

    assert payload[claims["issuer"]] == VECTORS["issuer"]
    assert payload[claims["subject"]] == VECTORS["subject"]
    assert payload[claims["token-type"]] == vector["token-type"]
    assert payload[claims["issued-at"]] == VECTORS["issued-at"]
    assert payload[claims["expires-at"]] == VECTORS["expires-at"]
    assert payload[claims["session-id"]] == VECTORS["session-id"]
    if vector["token-type"] == JWT_CONTRACT["token-types"]["refresh"]:
        assert payload[JWT_CONTRACT["refresh-token-id"]] == VECTORS["refresh-token-id"]
    else:
        assert JWT_CONTRACT["refresh-token-id"] not in payload

    # Verifiers that must reject the token, so the checks above cannot pass by accident.
    with pytest.raises(jwt.InvalidTokenError):
        TokenVerifier(f"{VECTORS['issuer']}-other", [_vector_key()]).verify(vector["token"])
    with pytest.raises(jwt.InvalidTokenError):
        TokenVerifier(VECTORS["issuer"], [generate_private_key().public_key()]).verify(vector["token"])


def test_contract_has_vectors_of_every_implementation() -> None:
    signed = {(vector["signed-by"], vector["token-type"]) for vector in VECTORS["tokens"]}

    assert signed == {(who, kind) for who in ("go", "python") for kind in JWT_CONTRACT["token-types"].values()}


def test_jwks_body_matches_contract(client: TestClient) -> None:
    response = client.get(JWT_CONTRACT["jwks-path"])

    assert response.status_code == 200
    assert response.json()["keys"], "the key set must list at least the signing key"
    assert _violations(response.json(), _schema("JWKSResponse")) == []


# ============ Wallet login ============

WALLET_LOGIN: dict[str, Any] = SHARED["wallet-login"]
WALLET_VECTOR: dict[str, Any] = WALLET_LOGIN["test-vector"]


def test_wallet_login_formats_are_the_ones_implemented() -> None:
    # services.auth.security.wallet builds EIP-4361 messages and checks EIP-191 signatures.
    assert (WALLET_LOGIN["message-format"], WALLET_LOGIN["signature"]) == ("eip-4361", "eip-191")


def test_sign_in_message_built_from_the_contract_fields_is_the_contract_message() -> None:
    # Every backend must render the same bytes: the message is what the wallet signs.
    message = SignInMessage(
        domain=WALLET_VECTOR["domain"],
        address=WALLET_VECTOR["address"],
        statement=WALLET_VECTOR["statement"],
        uri=WALLET_VECTOR["uri"],
        chain_id=WALLET_VECTOR["chain-id"],
        nonce=WALLET_VECTOR["nonce"],
        issued_at=datetime.fromisoformat(WALLET_VECTOR["issued-at"]),
        expires_at=datetime.fromisoformat(WALLET_VECTOR["expires-at"]),
    ).render()

    assert message == WALLET_VECTOR["message"]
    assert sign_in_nonce(message) == WALLET_VECTOR["nonce"]
    assert checksum_address(WALLET_VECTOR["address"].lower()) == WALLET_VECTOR["address"]


def test_contract_wallet_signature_verifies_only_for_its_message_and_address() -> None:
    address, message, signature = (WALLET_VECTOR[name] for name in ("address", "message", "signature"))

    assert verify_wallet_signature(address, message, signature)
    assert not verify_wallet_signature(address, message + " ", signature)
    assert not verify_wallet_signature("0x52908400098527886E0F7030069857D2E4169EE7", message, signature)


# ============ Validation failures ============


def _shape(schema: Any) -> Any:
    """Reduce a schema to what the contract fixes: types, enums, required lists and structure."""
    if not isinstance(schema, dict):
        return schema
    shape: dict[str, Any] = {}
    for key, value in schema.items():
        if key in ("type", "format", "enum", "$ref"):
            shape[key] = value
        elif key == "required":
            shape[key] = sorted(value)
        elif key == "properties":
            shape[key] = {name: _shape(prop) for name, prop in value.items()}
        elif key in ("items", "additionalProperties"):
            shape[key] = _shape(value)
    return shape


def test_validation_failure_is_answered_as_the_contract_says(client: TestClient) -> None:
    expected = SHARED["validation-error"]

    response = client.post("/api/v1/auth/login", json={})

    assert response.status_code == expected["status"]
    _assert_error_follows_the_model(response)
    body = response.json()["error"]
    assert body["details"][0]["reason"] == expected["reason"]
    assert "username" in body["message"]


@pytest.mark.parametrize("name", ["ErrorResponse", "ErrorDetail", "ErrorInfo"])
def test_documented_error_schema_matches_contract(name: str) -> None:
    # What /openapi.json tells API consumers must be the shared error body too.
    assert _shape(app.openapi()["components"]["schemas"][name]) == _shape(_schema(name))
    assert _shape(ERROR_SCHEMAS[name]) == _shape(_schema(name))


# ============ Pagination ============


@pytest.fixture
def pagination_client() -> TestClient:
    probe = FastAPI()
    register_exception_handlers(probe)

    @probe.get("/")
    async def items(params: PageParamsDep, search: str = "") -> dict[str, int | str]:
        return {"page": params.page, "page_size": params.page_size, "offset": params.offset, "search": search}

    return TestClient(probe)


def test_pagination_parameters_match_contract(pagination_client: TestClient) -> None:
    expected = SHARED["pagination"]
    defaults = pagination_client.get("/")
    assert defaults.status_code == 200
    assert defaults.json() == {"page": 1, "page_size": expected["default-page-size"], "offset": 0, "search": ""}

    query = {expected["page-param"]: 3, expected["page-size-param"]: 5, "search": "abc", "extra": "ignored"}
    response = pagination_client.get("/", params=query)
    assert response.status_code == 200
    assert response.json() == {"page": 3, "page_size": 5, "offset": 10, "search": "abc"}


@pytest.mark.parametrize("name", ["page", "page_size"])
def test_invalid_pagination_parameter_uses_the_shared_error(pagination_client: TestClient, name: str) -> None:
    response = pagination_client.get("/", params={name: 0})

    assert response.status_code == SHARED["validation-error"]["status"]
    error = response.json()["error"]
    assert error["details"][0]["reason"] == SHARED["validation-error"]["reason"]
    assert f"query.{name}" in error["message"]


@pytest.mark.parametrize(
    ("page", "page_size", "expected_offset"),
    [(1, 20, 0), (2, 20, 20), (3, 50, 100)],
)
def test_page_params_offset(page: int, page_size: int, expected_offset: int) -> None:
    assert PageParams(page=page, page_size=page_size).offset == expected_offset


@pytest.mark.parametrize(
    "items",
    [pytest.param([{"id": "a"}, {"id": "b"}], id="with-items"), pytest.param([], id="empty-page")],
)
def test_page_response_matches_contract(items: list[dict[str, str]]) -> None:
    body = json.loads(page_response(items, total=len(items), page=1, page_size=20).body)

    assert _violations(body, _schema("PageResponse")) == []
    # An empty page is an empty array, never null.
    assert body == {"list": items, "total": len(items), "page": 1, "page_size": 20}


# ============ Optional features ============

_PATH_PARAMETER = re.compile(r"\{[^}]+\}")


def _normalize(operation: str) -> str:
    """Blank out path parameter names, which the contract leaves free."""
    return _PATH_PARAMETER.sub("{}", operation)


@pytest.mark.parametrize("feature", sorted(SHARED["optional-features"]))
def test_optional_feature_is_served_whole_and_only_at_its_paths(feature: str) -> None:
    spec = SHARED["optional-features"][feature]
    wanted = {_normalize(operation) for operation in spec["operations"]}
    served = {
        _normalize(f"{method.upper()} {path}")
        for path, operations in app.openapi()["paths"].items()
        for method in HTTP_METHODS
        if method in operations
    }

    missing = sorted(wanted - served)
    assert missing in ([], sorted(wanted)), f"feature {feature} is only partly served; missing {missing}"
    stray = sorted(op for op in served if f"/{spec['segment']}" in op and op not in wanted)
    assert stray == [], f"paths using the {spec['segment']!r} segment outside the feature: {stray}"


# ============ OAuth authorization of the MCP endpoint ============

MCP_OAUTH = SHARED["mcp-oauth"]


def test_mcp_oauth_names_match_constants() -> None:
    assert MCP_OAUTH["scope"] == oauth.SCOPE_MCP
    assert MCP_OAUTH["resource-path"] == oauth.RESOURCE_PATH == MCP_PATH
    assert MCP_OAUTH["access-token-type"] == TOKEN_TYPE_MCP_ACCESS
    assert MCP_OAUTH["refresh-token-type"] == TOKEN_TYPE_MCP_REFRESH
    assert MCP_OAUTH["code-challenge-method"] == oauth.CODE_CHALLENGE_METHOD
    assert MCP_OAUTH["login-return-parameter"] == oauth.LOGIN_RETURN_PARAMETER


def test_pkce_test_vector_is_accepted_and_only_for_its_verifier() -> None:
    vector = MCP_OAUTH["pkce-test-vector"]
    verifier, challenge = vector["code-verifier"], vector["code-challenge"]

    assert oauth.valid_challenge(challenge)
    assert oauth.verify_challenge(verifier, challenge)
    # Any other verifier, however close, is refused.
    assert not oauth.verify_challenge(verifier[:-1] + "l", challenge)
    assert not oauth.verify_challenge(verifier + "k", challenge)
    assert not oauth.verify_challenge("", challenge)
