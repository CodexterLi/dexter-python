"""
Tests for the request ID: assignment, validation of incoming values, the response
header on every kind of response, and the log context.
"""

import uuid
from collections.abc import Iterator

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from loguru import logger

from app.core.request_id import REQUEST_ID_HEADER, RequestIDMiddleware, get_request_id, is_valid_request_id
from services.auth.api.dependencies import get_auth_service, get_current_active_user
from services.auth.main import app

TRUSTED_ORIGIN = "https://app.example.com"
UNTRUSTED_ORIGIN = "https://evil.example.net"


def _probe_client() -> TestClient:
    probe = FastAPI()
    probe.add_middleware(RequestIDMiddleware)

    @probe.get("/whoami")
    async def whoami(request: Request) -> dict[str, str]:
        logger.info("handling whoami")
        return {"context": get_request_id(), "state": request.state.request_id}

    return TestClient(probe)


@pytest.fixture
def client() -> Iterator[TestClient]:
    # No `with` block, so the lifespan (database / Redis startup) is not run; the auth
    # service is replaced because building the real one opens a database session.
    app.dependency_overrides[get_auth_service] = object
    try:
        yield TestClient(app, raise_server_exceptions=False)
    finally:
        app.dependency_overrides.pop(get_auth_service)


@pytest.fixture
def log_records() -> Iterator[list[dict]]:
    records: list[dict] = []
    sink_id = logger.add(lambda message: records.append(message.record), level="INFO")
    try:
        yield records
    finally:
        logger.remove(sink_id)


def test_http_client_keeps_query_values_out_of_request_logs(log_records: list[dict]) -> None:
    response = _probe_client().get("/whoami", params={"state": "private-query-value"})

    assert response.status_code == 200
    assert any(record["message"] == "handling whoami" for record in log_records)
    assert all("private-query-value" not in record["message"] for record in log_records)


# ============ Assignment ============


@pytest.mark.parametrize(
    ("incoming", "adopted"),
    [
        pytest.param(None, False, id="generated-when-absent"),
        pytest.param("gateway-req_01.A", True, id="well-formed-is-adopted"),
        pytest.param("abc def", False, id="malformed-is-replaced"),
        pytest.param("a" * 65, False, id="oversized-is-replaced"),
    ],
)
def test_request_id_is_assigned(incoming: str | None, adopted: bool) -> None:
    headers = {REQUEST_ID_HEADER: incoming} if incoming is not None else {}

    response = _probe_client().get("/whoami", headers=headers)

    request_id = response.headers[REQUEST_ID_HEADER]
    assert response.json() == {"context": request_id, "state": request_id}
    if adopted:
        assert request_id == incoming
    else:
        assert request_id != incoming
        assert uuid.UUID(request_id).version == 7


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("019a2b31-fa82-7e7a-9ab2-b543809a7f16", True, id="uuid"),
        pytest.param("req_01.ABC-xyz", True, id="letters-digits-separators"),
        pytest.param("a" * 64, True, id="longest-accepted"),
        pytest.param(None, False, id="missing"),
        pytest.param("", False, id="empty"),
        pytest.param("a" * 65, False, id="too-long"),
        pytest.param("abc def", False, id="space"),
        pytest.param("abc\ninjected=1", False, id="newline-log-injection"),
        pytest.param('abc"def', False, id="quote"),
        pytest.param("请求", False, id="non-ascii"),
    ],
)
def test_is_valid_request_id(value: str | None, expected: bool) -> None:
    assert is_valid_request_id(value) is expected


def test_request_id_does_not_leak_between_requests() -> None:
    client = _probe_client()

    first = client.get("/whoami").headers[REQUEST_ID_HEADER]
    second = client.get("/whoami").headers[REQUEST_ID_HEADER]

    assert first != second
    assert get_request_id() == ""


# ============ Logs ============


def test_log_records_carry_the_request_id(log_records: list[dict]) -> None:
    response = _probe_client().get("/whoami")

    record = next(record for record in log_records if record["message"] == "handling whoami")
    assert record["extra"]["request_id"] == response.headers[REQUEST_ID_HEADER]


# ============ Every response of the real app carries the header ============


def test_unknown_route_carries_request_id(client: TestClient) -> None:
    response = client.get("/api/v1/does-not-exist", headers={REQUEST_ID_HEADER: "client-supplied-1"})

    assert response.status_code == 404
    assert response.headers[REQUEST_ID_HEADER] == "client-supplied-1"


def test_csrf_rejection_carries_request_id(client: TestClient) -> None:
    response = client.post("/api/v1/auth/logout", headers={"Sec-Fetch-Site": "cross-site", "Origin": UNTRUSTED_ORIGIN})

    assert response.status_code == 403
    assert uuid.UUID(response.headers[REQUEST_ID_HEADER]).version == 7


def test_cors_preflight_carries_request_id(client: TestClient) -> None:
    response = client.options(
        "/api/v1/auth/login",
        headers={"Origin": TRUSTED_ORIGIN, "Access-Control-Request-Method": "POST"},
    )

    assert response.status_code == 200
    assert REQUEST_ID_HEADER in response.headers


def test_cross_origin_scripts_may_read_the_request_id_and_retry_after(client: TestClient) -> None:
    response = client.get("/api/v1/does-not-exist", headers={"Origin": TRUSTED_ORIGIN})

    exposed = {name.strip() for name in response.headers["access-control-expose-headers"].split(",")}
    assert exposed == {REQUEST_ID_HEADER, "Retry-After"} == {"X-Request-ID", "Retry-After"}


def test_unexpected_error_carries_request_id_and_logs_it(client: TestClient, log_records: list[dict]) -> None:
    # The 500 handler runs outside the middleware stack, so it must set the header
    # and the log field itself.
    def explode() -> None:
        raise RuntimeError("boom")

    app.dependency_overrides[get_current_active_user] = explode
    try:
        response = client.get("/api/v1/auth/me")
    finally:
        app.dependency_overrides.pop(get_current_active_user)

    assert response.status_code == 500
    request_id = response.headers[REQUEST_ID_HEADER]
    assert uuid.UUID(request_id).version == 7
    record = next(record for record in log_records if record["message"].startswith("Unhandled exception"))
    assert record["extra"]["request_id"] == request_id
    assert record["message"] == "Unhandled exception: GET /api/v1/auth/me"
    assert record["exception"] is not None
