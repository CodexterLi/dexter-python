import uuid
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.exceptions import register_exception_handlers
from services.auth.api.dependencies import get_auth_service, get_current_active_user
from services.auth.api.routes import api_keys
from services.auth.models.api_key import ApiKey
from services.auth.models.user import User

USER_ID = uuid.uuid7()
KEY_ID = uuid.uuid7()


class FakeAuthService:
    """Stand-in for AuthService that records the IDs the routes pass down."""

    def __init__(self, *, found: bool = True, keys: list[ApiKey] | None = None) -> None:
        self.found = found
        self.keys = keys
        self.calls: list[tuple[str, tuple]] = []

    async def create_api_key(self, user_id: uuid.UUID, name: str, expires_in: int | None = None) -> tuple[ApiKey, str]:
        self.calls.append(("create", (user_id, name, expires_in)))
        return _api_key(user_id=user_id, name=name), "plain-secret"

    async def list_api_keys(self, user_id: uuid.UUID) -> list[ApiKey]:
        self.calls.append(("list", (user_id,)))
        return self.keys if self.keys is not None else [_api_key(user_id=user_id)]

    async def revoke_api_key(self, api_key_id: uuid.UUID, user_id: uuid.UUID) -> bool:
        self.calls.append(("revoke", (api_key_id, user_id)))
        return self.found

    async def delete_api_key(self, api_key_id: uuid.UUID, user_id: uuid.UUID) -> bool:
        self.calls.append(("delete", (api_key_id, user_id)))
        return self.found


def _api_key(*, user_id: uuid.UUID, name: str = "ci") -> ApiKey:
    now = datetime.now(UTC)
    return ApiKey(
        id=KEY_ID, user_id=user_id, name=name, key="dk_test", secret_hash="hash", is_active=True, created_at=now
    )


def _client(service: FakeAuthService) -> TestClient:
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(api_keys.router, prefix="/api/v1/api-keys")
    app.dependency_overrides[get_current_active_user] = lambda: User(id=USER_ID, username="alice", is_active=True)
    app.dependency_overrides[get_auth_service] = lambda: service
    return TestClient(app)


def test_create_api_key_returns_uuid_string_id() -> None:
    service = FakeAuthService()

    response = _client(service).post("/api/v1/api-keys", json={"name": "ci"})

    assert response.status_code == 201
    assert response.json()["id"] == str(KEY_ID)
    assert service.calls == [("create", (USER_ID, "ci", None))]


def test_list_api_keys_serializes_ids_as_uuid_strings() -> None:
    response = _client(FakeAuthService()).get("/api/v1/api-keys")

    assert response.status_code == 200
    assert [item["id"] for item in response.json()] == [str(KEY_ID)]


@pytest.mark.parametrize(
    ("method", "path", "action"),
    [
        ("PUT", f"/api/v1/api-keys/{KEY_ID}/revoke", "revoke"),
        ("DELETE", f"/api/v1/api-keys/{KEY_ID}", "delete"),
    ],
)
def test_api_key_mutation_passes_uuid_ids_to_service(method: str, path: str, action: str) -> None:
    service = FakeAuthService()

    response = _client(service).request(method, path)

    assert response.status_code == 204
    assert service.calls == [(action, (KEY_ID, USER_ID))]


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("PUT", f"/api/v1/api-keys/{KEY_ID}/revoke"),
        ("DELETE", f"/api/v1/api-keys/{KEY_ID}"),
    ],
)
def test_api_key_mutation_returns_404_for_unknown_key(method: str, path: str) -> None:
    response = _client(FakeAuthService(found=False)).request(method, path)

    assert response.status_code == 404


@pytest.mark.parametrize(
    ("method", "path"),
    [
        # Legacy Snowflake-style integer IDs are no longer valid path parameters.
        ("PUT", "/api/v1/api-keys/1953000000000000001/revoke"),
        ("DELETE", "/api/v1/api-keys/1953000000000000001"),
        ("DELETE", "/api/v1/api-keys/not-a-uuid"),
    ],
)
def test_api_key_mutation_rejects_non_uuid_id(method: str, path: str) -> None:
    service = FakeAuthService()

    response = _client(service).request(method, path)

    # A malformed ID is a bad request (400 / INVALID_REQUEST), as in the Go backend.
    assert response.status_code == 400
    assert response.json()["error"]["details"][0]["reason"] == "INVALID_REQUEST"
    assert service.calls == []


def test_api_key_fields_without_a_value_are_omitted_not_null() -> None:
    # Shared contract: an optional field with no value is left out of the response,
    # as the Go backend's omitempty does. It used to be sent as null.
    used_at = datetime(2026, 5, 1, 12, 0, tzinfo=UTC)
    fresh = _api_key(user_id=USER_ID, name="never-expires")
    used = _api_key(user_id=USER_ID, name="used")
    used.expires_at = used_at
    used.last_used_at = used_at

    listed = _client(FakeAuthService(keys=[fresh, used])).get("/api/v1/api-keys").json()

    assert set(listed[0]) == {"id", "name", "key", "is_active", "created_at"}
    assert set(listed[1]) == {"id", "name", "key", "is_active", "created_at", "expires_at", "last_used_at"}
    assert listed[1]["expires_at"] == listed[1]["last_used_at"] == "2026-05-01T12:00:00Z"
    assert None not in listed[0].values()


def test_created_api_key_without_expiry_has_no_expires_at() -> None:
    created = _client(FakeAuthService()).post("/api/v1/api-keys", json={"name": "ci"}).json()

    assert "expires_at" not in created
    assert set(created) == {"id", "name", "key", "secret", "created_at"}


def test_empty_api_key_list_is_an_empty_array() -> None:
    response = _client(FakeAuthService(keys=[])).get("/api/v1/api-keys")

    assert response.status_code == 200
    assert response.json() == []
