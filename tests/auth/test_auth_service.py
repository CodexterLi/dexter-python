import uuid
from datetime import UTC, datetime, timedelta, timezone

import pytest

from app.core.time import utc_now
from services.auth.models.api_key import ApiKey
from services.auth.models.user import User
from services.auth.security import hash_secret
from services.auth.services import AuthService

SECRET = "plain-secret"
USER = User(id=uuid.uuid7(), username="alice", is_active=True)


class FakeApiKeyRepository:
    """In-memory stand-in for ApiKeyRepository."""

    def __init__(self, stored: ApiKey | None = None) -> None:
        self.stored = stored
        self.created: list[ApiKey] = []

    async def create(self, api_key: ApiKey) -> ApiKey:
        self.created.append(api_key)
        return api_key

    async def get_by_key(self, key: str) -> ApiKey | None:
        return self.stored

    async def update_last_used(self, api_key_id: uuid.UUID) -> None:
        return None


class FakeUserRepository:
    """In-memory stand-in for UserRepository."""

    async def get_by_id(self, user_id: uuid.UUID) -> User | None:
        return USER if user_id == USER.id else None


def _service(stored: ApiKey | None = None) -> tuple[AuthService, FakeApiKeyRepository]:
    service = AuthService(db=None, redis=None)  # the repositories below replace every use of the session
    keys = FakeApiKeyRepository(stored)
    service.api_key_repository = keys
    service.user_repository = FakeUserRepository()
    return service, keys


@pytest.fixture(scope="module")
def secret_hash() -> str:
    return hash_secret(SECRET)


def _stored_key(secret_hash: str, expires_at: datetime | None) -> ApiKey:
    return ApiKey(
        id=uuid.uuid7(), user_id=USER.id, name="ci", key="dk_test", secret_hash=secret_hash, expires_at=expires_at
    )


@pytest.mark.asyncio
async def test_create_api_key_uses_timezone_aware_utc_timestamps() -> None:
    # Regression test: naive datetimes written to TIMESTAMPTZ columns are read by the
    # driver as host-local time, which shifted every stored instant by the UTC offset
    # and made short-lived keys expire the moment they were created on non-UTC hosts.
    service, keys = _service()

    api_key, _secret = await service.create_api_key(USER.id, "ci", expires_in=60)

    assert keys.created == [api_key]
    for field in ("created_at", "updated_at", "expires_at"):
        value = getattr(api_key, field)
        assert value.tzinfo is not None, f"{field} must be timezone-aware"
        assert value.utcoffset() == timedelta(0), f"{field} must be UTC"
    assert api_key.expires_at - api_key.created_at == timedelta(seconds=60)
    assert abs(api_key.created_at - utc_now()) < timedelta(seconds=5)


@pytest.mark.asyncio
async def test_create_api_key_without_ttl_never_expires() -> None:
    service, _keys = _service()

    api_key, _secret = await service.create_api_key(USER.id, "ci")

    assert api_key.expires_at is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "zone",
    [UTC, timezone(timedelta(hours=8)), timezone(timedelta(hours=-5))],
    ids=["utc", "utc+8", "utc-5"],
)
@pytest.mark.parametrize(
    ("offset_seconds", "expected_valid"),
    [(60, True), (-60, False)],
    ids=["expires-in-a-minute", "expired-a-minute-ago"],
)
async def test_authenticate_api_key_compares_expiry_as_an_instant(
    secret_hash: str, zone: timezone, offset_seconds: int, expected_valid: bool
) -> None:
    # The same instant must give the same answer whatever timezone it is expressed in.
    expires_at = (utc_now() + timedelta(seconds=offset_seconds)).astimezone(zone)
    service, _keys = _service(_stored_key(secret_hash, expires_at))

    if expected_valid:
        assert await service.authenticate_api_key("dk_test", SECRET) is USER
    else:
        with pytest.raises(ValueError, match="API key has expired"):
            await service.authenticate_api_key("dk_test", SECRET)


@pytest.mark.asyncio
async def test_authenticate_api_key_accepts_key_without_expiry(secret_hash: str) -> None:
    service, _keys = _service(_stored_key(secret_hash, None))

    assert await service.authenticate_api_key("dk_test", SECRET) is USER
