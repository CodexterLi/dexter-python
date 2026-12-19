"""Passkeys (WebAuthn): real ceremonies run end to end against a software authenticator."""

import base64
import hashlib
import json
import os
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import cbor2
import fakeredis
import pytest
import time_machine
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from redis.exceptions import ConnectionError as RedisConnectionError

from app.core.errors import ErrorReason
from app.core.exceptions import APIException, BadRequestException, ConflictException, register_exception_handlers
from app.core.time import utc_now
from services.auth.api.dependencies import CurrentUser, get_auth_service, get_passkey_service
from services.auth.api.routes import passkeys as passkey_routes
from services.auth.api.routes.auth import login, passkey
from services.auth.config import Settings
from services.auth.models.passkey import Passkey
from services.auth.models.user import User
from services.auth.redis_keys import AuthKeys
from services.auth.security import ACCESS_TOKEN_COOKIE_NAME, REFRESH_TOKEN_COOKIE_NAME
from services.auth.services import AuthService
from services.auth.services.exceptions import (
    PasskeyNotFoundException,
    PasskeyRegistrationExpiredException,
    PasskeyRegistrationRejectedException,
    PasskeyRejectedException,
    PasskeySignInExpiredException,
    UserInactiveException,
)
from services.auth.services.passkeys import PasskeyService

from .helpers import PASSWORD, FakeUserRepository, build_service, claims_of, password_user, session_count

RP_ID = "localhost"
ORIGIN = "http://localhost:5173"
CHALLENGE_TTL = timedelta(seconds=300)

ErrorBody = Callable[[int, str, str, str], dict[str, Any]]

# Authenticator data flags.
USER_PRESENT, USER_VERIFIED, ATTESTED_CREDENTIAL_DATA = 0x01, 0x04, 0x40


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


@dataclass
class _Credential:
    key: ec.EllipticCurvePrivateKey
    user_handle: bytes
    counter: int = 0


class Authenticator:
    """A software authenticator: an ES256 key per credential and "none" attestation.

    `create` and `get` do what navigator.credentials.create() / get() do with the
    options the server issued, and return what credential.toJSON() would.
    """

    def __init__(self, rp_id: str = RP_ID, origin: str = ORIGIN) -> None:
        self.rp_id, self.origin = rp_id, origin
        self.credentials: dict[bytes, _Credential] = {}

    def create(self, options: dict[str, Any], *, credential_id: bytes | None = None) -> dict[str, Any]:
        credential_id = credential_id or os.urandom(32)
        credential = _Credential(ec.generate_private_key(ec.SECP256R1()), _unb64(options["user"]["id"]))
        self.credentials[credential_id] = credential

        numbers = credential.key.public_key().public_numbers()
        cose_key = {1: 2, 3: -7, -1: 1, -2: numbers.x.to_bytes(32, "big"), -3: numbers.y.to_bytes(32, "big")}
        attested = bytes(16) + len(credential_id).to_bytes(2, "big") + credential_id + cbor2.dumps(cose_key)
        auth_data = self._auth_data(USER_PRESENT | USER_VERIFIED | ATTESTED_CREDENTIAL_DATA, 0) + attested
        attestation = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth_data})
        return {
            "id": _b64(credential_id),
            "rawId": _b64(credential_id),
            "type": "public-key",
            "authenticatorAttachment": "platform",
            "response": {
                "clientDataJSON": _b64(self._client_data("webauthn.create", options["challenge"])),
                "attestationObject": _b64(attestation),
                "transports": ["internal"],
            },
            "clientExtensionResults": {"credProps": {"rk": True}},
        }

    def get(
        self,
        options: dict[str, Any],
        *,
        credential_id: bytes | None = None,
        counter: int | None = None,
        key: ec.EllipticCurvePrivateKey | None = None,
        user_handle: bytes | None = None,
    ) -> dict[str, Any]:
        """Assert with one of this authenticator's credentials (the only one unless named).

        `counter`, `key` and `user_handle` replace what an honest authenticator would use.
        """
        credential_id = credential_id or next(iter(self.credentials))
        credential = self.credentials.get(credential_id) or _Credential(
            ec.generate_private_key(ec.SECP256R1()), user_handle or b""
        )
        credential.counter = credential.counter + 1 if counter is None else counter

        auth_data = self._auth_data(USER_PRESENT | USER_VERIFIED, credential.counter)
        client_data = self._client_data("webauthn.get", options["challenge"])
        signed = auth_data + hashlib.sha256(client_data).digest()
        signature = (key or credential.key).sign(signed, ec.ECDSA(hashes.SHA256()))
        return {
            "id": _b64(credential_id),
            "rawId": _b64(credential_id),
            "type": "public-key",
            "response": {
                "clientDataJSON": _b64(client_data),
                "authenticatorData": _b64(auth_data),
                "signature": _b64(signature),
                "userHandle": _b64(user_handle or credential.user_handle),
            },
            "clientExtensionResults": {},
        }

    def _auth_data(self, flags: int, counter: int) -> bytes:
        return hashlib.sha256(self.rp_id.encode()).digest() + bytes([flags]) + counter.to_bytes(4, "big")

    def _client_data(self, kind: str, challenge: str) -> bytes:
        return json.dumps({"type": kind, "challenge": challenge, "origin": self.origin, "crossOrigin": False}).encode()


class FakePasskeyRepository:
    """In-memory stand-in for PasskeyRepository."""

    def __init__(self) -> None:
        self.passkeys: dict[uuid.UUID, Passkey] = {}
        self.error: Exception | None = None  # raised by every call when set, to simulate an unreachable database

    def _check(self) -> None:
        if self.error is not None:
            raise self.error

    async def create(self, passkey: Passkey) -> Passkey:
        self._check()
        if any(stored.credential_id == passkey.credential_id for stored in self.passkeys.values()):
            raise ConflictException("This passkey is already registered")
        passkey.id, passkey.created_at = uuid.uuid7(), utc_now()
        self.passkeys[passkey.id] = passkey
        return passkey

    async def get_by_credential_id(self, credential_id: bytes) -> Passkey | None:
        self._check()
        return next((stored for stored in self.passkeys.values() if stored.credential_id == credential_id), None)

    async def list_by_user_id(self, user_id: uuid.UUID) -> list[Passkey]:
        self._check()
        return [stored for stored in reversed(self.passkeys.values()) if stored.user_id == user_id]

    async def update_usage(self, passkey_id: uuid.UUID, credential: dict[str, Any], used_at: datetime) -> None:
        self._check()
        self.passkeys[passkey_id].credential = credential
        self.passkeys[passkey_id].last_used_at = used_at

    async def delete(self, passkey_id: uuid.UUID, user_id: uuid.UUID) -> bool:
        self._check()
        stored = self.passkeys.get(passkey_id)
        if stored is None or stored.user_id != user_id:
            return False
        del self.passkeys[passkey_id]
        return True


class FakeSession:
    """Stands in for the database session: the service only commits through it."""

    async def commit(self) -> None:
        return None


@pytest.fixture
def alice(users: FakeUserRepository) -> User:
    user = password_user("alice")
    users.users[user.id] = user
    return user


@pytest.fixture
def bob(users: FakeUserRepository) -> User:
    user = password_user("bob")
    users.users[user.id] = user
    return user


@pytest.fixture
def repository() -> FakePasskeyRepository:
    return FakePasskeyRepository()


def _passkey_service(
    redis: fakeredis.FakeAsyncRedis, users: FakeUserRepository, repository: FakePasskeyRepository
) -> PasskeyService:
    service = PasskeyService(db=FakeSession(), redis=redis, auth_service=build_service(redis, users))
    service.user_repository = users
    service.passkey_repository = repository
    return service


@pytest.fixture
def passkeys(
    redis: fakeredis.FakeAsyncRedis, users: FakeUserRepository, repository: FakePasskeyRepository
) -> PasskeyService:
    return _passkey_service(redis, users, repository)


@pytest.fixture
def device() -> Authenticator:
    return Authenticator()


async def _register(passkeys: PasskeyService, user: User, device: Authenticator, name: str | None = None) -> Passkey:
    """Take a user through the whole registration ceremony."""
    options = await passkeys.begin_registration(user)
    return await passkeys.finish_registration(user, name, device.create(options))


# ============ Ceremonies ============


@pytest.mark.asyncio
async def test_register_then_sign_in(
    passkeys: PasskeyService, service: AuthService, alice: User, device: Authenticator, clock: time_machine.Traveller
) -> None:
    created = await _register(passkeys, alice, device, "Laptop")

    assert (created.user_id, created.name, created.last_used_at) == (alice.id, "Laptop", None)
    assert created.credential_id in device.credentials
    # The record is stored whole: sign-in needs the public key and the counter.
    assert {"id", "public_key", "sign_count", "backed_up", "device_type"} <= set(created.credential)
    assert created.credential["sign_count"] == 0

    clock.shift(timedelta(minutes=1))
    user, tokens = await passkeys.finish_sign_in(device.get(await passkeys.begin_sign_in()))

    assert user is alice
    # An ordinary session, started the way every other login starts one.
    assert claims_of(tokens["access_token"])["sid"] == claims_of(tokens["refresh_token"])["sid"]
    assert await service.authenticate(tokens["access_token"]) is alice
    # The record follows the authenticator: the counter moved and the use is noted.
    assert created.credential["sign_count"] == 1
    assert created.last_used_at == utc_now()

    # The next sign-in works too, with a counter that moved on again.
    await passkeys.finish_sign_in(device.get(await passkeys.begin_sign_in()))
    assert created.credential["sign_count"] == 2


@pytest.mark.asyncio
async def test_registration_options(
    passkeys: PasskeyService, redis: fakeredis.FakeAsyncRedis, alice: User, device: Authenticator
) -> None:
    options = await passkeys.begin_registration(alice)

    assert options["rp"] == {"id": "localhost", "name": "Dexter Test"}
    # The user handle is the user ID's 16 bytes.
    assert _unb64(options["user"]["id"]) == alice.id.bytes
    assert options["user"]["name"] == "alice"
    # A discoverable credential is required: signing in names no user.
    assert options["authenticatorSelection"]["residentKey"] == "required"
    assert options["authenticatorSelection"]["requireResidentKey"] is True
    assert options["attestation"] == "none"
    assert options.get("excludeCredentials", []) == []
    assert len(_unb64(options["challenge"])) >= 32
    # The challenge waits in the single-use store, for a limited time.
    assert await redis.pttl(AuthKeys.challenge("passkey_register", options["challenge"])) == 300_000

    # The credentials the user already has are excluded, so one authenticator does not register twice.
    created = await passkeys.finish_registration(alice, None, device.create(options))
    again = await passkeys.begin_registration(alice)
    assert [_unb64(entry["id"]) for entry in again["excludeCredentials"]] == [created.credential_id]
    assert again["challenge"] != options["challenge"]


@pytest.mark.asyncio
async def test_sign_in_options_name_no_user(passkeys: PasskeyService, redis: fakeredis.FakeAsyncRedis) -> None:
    options = await passkeys.begin_sign_in()

    assert options["rpId"] == "localhost"
    assert options.get("allowCredentials", []) == []
    assert await redis.pttl(AuthKeys.challenge("passkey_login", options["challenge"])) == 300_000


# ============ Registration refused ============


@pytest.mark.asyncio
async def test_registration_response_works_once(passkeys: PasskeyService, alice: User, device: Authenticator) -> None:
    response = device.create(await passkeys.begin_registration(alice))
    await passkeys.finish_registration(alice, None, response)

    with pytest.raises(PasskeyRegistrationExpiredException) as refusal:
        await passkeys.finish_registration(alice, None, response)

    assert (refusal.value.status_code, refusal.value.reason) == (400, ErrorReason.INVALID_REQUEST)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "authenticator",
    [
        pytest.param(Authenticator(origin="https://evil.example.net"), id="a-page-of-another-origin"),
        pytest.param(Authenticator(rp_id="evil.example.net"), id="another-relying-party"),
    ],
)
async def test_registration_from_elsewhere_is_refused(
    passkeys: PasskeyService, repository: FakePasskeyRepository, alice: User, authenticator: Authenticator
) -> None:
    response = authenticator.create(await passkeys.begin_registration(alice))

    with pytest.raises(PasskeyRegistrationRejectedException) as refusal:
        await passkeys.finish_registration(alice, None, response)

    assert (refusal.value.status_code, refusal.value.reason) == (400, ErrorReason.INVALID_REQUEST)
    # The cause stays in the log.
    assert refusal.value.message == "Passkey registration could not be verified"
    assert repository.passkeys == {}


@pytest.mark.asyncio
async def test_registration_with_a_challenge_issued_to_another_user_is_refused(
    passkeys: PasskeyService, repository: FakePasskeyRepository, alice: User, bob: User, device: Authenticator
) -> None:
    response = device.create(await passkeys.begin_registration(alice))

    with pytest.raises(PasskeyRegistrationRejectedException):
        await passkeys.finish_registration(bob, None, response)

    assert repository.passkeys == {}


@pytest.mark.asyncio
async def test_credential_that_is_already_registered_is_a_conflict(
    passkeys: PasskeyService, repository: FakePasskeyRepository, alice: User, bob: User, device: Authenticator
) -> None:
    created = await _register(passkeys, alice, device)
    # An authenticator that ignores the exclusion list, or the same credential offered for another account.
    response = device.create(await passkeys.begin_registration(bob), credential_id=created.credential_id)

    with pytest.raises(ConflictException) as refusal:
        await passkeys.finish_registration(bob, None, response)

    assert (refusal.value.status_code, refusal.value.reason) == (409, ErrorReason.ALREADY_EXISTS)
    assert list(repository.passkeys) == [created.id]


@pytest.mark.asyncio
async def test_registration_challenge_expires(
    passkeys: PasskeyService, alice: User, device: Authenticator, clock: time_machine.Traveller
) -> None:
    response = device.create(await passkeys.begin_registration(alice))
    clock.shift(CHALLENGE_TTL - timedelta(seconds=1))
    await passkeys.finish_registration(alice, None, response)

    response = Authenticator().create(await passkeys.begin_registration(alice))
    clock.shift(CHALLENGE_TTL + timedelta(seconds=1))
    with pytest.raises(PasskeyRegistrationExpiredException):
        await passkeys.finish_registration(alice, None, response)


@pytest.mark.asyncio
async def test_registration_is_refused_for_a_disabled_user(
    passkeys: PasskeyService, alice: User, device: Authenticator
) -> None:
    options = await passkeys.begin_registration(alice)
    alice.is_active = False

    with pytest.raises(UserInactiveException) as refusal:
        await passkeys.finish_registration(alice, None, device.create(options))
    with pytest.raises(UserInactiveException):
        await passkeys.begin_registration(alice)

    assert (refusal.value.status_code, refusal.value.reason) == (403, ErrorReason.USER_INACTIVE)


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{}, {"id": "x"}, {"id": "x", "rawId": "x", "type": "public-key", "response": {}}])
async def test_body_that_is_not_a_webauthn_response_is_a_bad_request(
    passkeys: PasskeyService, alice: User, body: dict[str, Any]
) -> None:
    with pytest.raises(BadRequestException, match="not a WebAuthn registration response"):
        await passkeys.finish_registration(alice, None, body)
    with pytest.raises(BadRequestException, match="not a WebAuthn authentication response"):
        await passkeys.finish_sign_in(body)


# ============ Sign-in refused ============

# What a refused sign-in submits, given the device holding alice's passkey and the options issued.
Forgery = Callable[[Authenticator, dict[str, Any]], dict[str, Any]]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "forge",
    [
        pytest.param(
            lambda device, options: Authenticator().get(options, credential_id=os.urandom(32)),
            id="a-passkey-nobody-registered",
        ),
        pytest.param(
            lambda device, options: device.get(options, key=ec.generate_private_key(ec.SECP256R1())),
            id="a-registered-credential-id-signed-with-another-key",
        ),
        pytest.param(
            lambda device, options: _from(device, origin="https://evil.example.net").get(options),
            id="a-page-of-another-origin",
        ),
        pytest.param(
            lambda device, options: _from(device, rp_id="evil.example.net").get(options),
            id="another-relying-party",
        ),
        pytest.param(
            lambda device, options: device.get(options, counter=1), id="a-signature-counter-that-went-backwards"
        ),
        pytest.param(
            lambda device, options: device.get(options, user_handle=uuid.uuid7().bytes),
            id="a-user-handle-naming-another-user",
        ),
    ],
)
async def test_sign_in_is_refused(
    passkeys: PasskeyService, redis: fakeredis.FakeAsyncRedis, alice: User, device: Authenticator, forge: Forgery
) -> None:
    created = await _register(passkeys, alice, device)
    # Two honest sign-ins first, so the stored counter is 2 and an assertion with counter 1 is a step back.
    for _ in range(2):
        await passkeys.finish_sign_in(device.get(await passkeys.begin_sign_in()))
    await passkeys.auth_service.revoke_sessions(alice.id)

    with pytest.raises(PasskeyRejectedException) as refusal:
        await passkeys.finish_sign_in(forge(device, await passkeys.begin_sign_in()))

    assert (refusal.value.status_code, refusal.value.reason) == (401, ErrorReason.INVALID_CREDENTIALS)
    # The cause stays in the log.
    assert refusal.value.message == "Passkey could not be verified"
    assert await session_count(redis) == 0, "a refused sign-in left a session behind"
    assert created.credential["sign_count"] == 2, "a refused sign-in changed the stored record"


def _from(device: Authenticator, **elsewhere: str) -> Authenticator:
    """The same credentials, used from another page or for another relying party."""
    moved = Authenticator(**({"rp_id": device.rp_id, "origin": device.origin} | elsewhere))
    moved.credentials = device.credentials
    return moved


@pytest.mark.asyncio
async def test_assertion_works_once(passkeys: PasskeyService, alice: User, device: Authenticator) -> None:
    await _register(passkeys, alice, device)
    assertion = device.get(await passkeys.begin_sign_in())
    await passkeys.finish_sign_in(assertion)

    with pytest.raises(PasskeySignInExpiredException) as refusal:
        await passkeys.finish_sign_in(assertion)

    assert (refusal.value.status_code, refusal.value.reason) == (401, ErrorReason.INVALID_CREDENTIALS)


@pytest.mark.asyncio
async def test_failed_assertion_uses_up_its_challenge(
    passkeys: PasskeyService, alice: User, device: Authenticator
) -> None:
    await _register(passkeys, alice, device)
    options = await passkeys.begin_sign_in()
    with pytest.raises(PasskeyRejectedException):
        await passkeys.finish_sign_in(device.get(options, key=ec.generate_private_key(ec.SECP256R1())))

    # Even the right signature is too late now.
    with pytest.raises(PasskeySignInExpiredException):
        await passkeys.finish_sign_in(device.get(options))


@pytest.mark.asyncio
async def test_sign_in_challenge_expires_and_is_not_interchangeable(
    passkeys: PasskeyService, alice: User, device: Authenticator, clock: time_machine.Traveller
) -> None:
    await _register(passkeys, alice, device)

    options = await passkeys.begin_sign_in()
    clock.shift(CHALLENGE_TTL + timedelta(seconds=1))
    with pytest.raises(PasskeySignInExpiredException):
        await passkeys.finish_sign_in(device.get(options))

    # A registration challenge does not answer a sign-in.
    with pytest.raises(PasskeySignInExpiredException):
        await passkeys.finish_sign_in(device.get(await passkeys.begin_registration(alice)))


@pytest.mark.asyncio
async def test_deleted_passkey_no_longer_signs_in(passkeys: PasskeyService, alice: User, device: Authenticator) -> None:
    created = await _register(passkeys, alice, device)
    await passkeys.delete_passkey(alice.id, created.id)

    with pytest.raises(PasskeyRejectedException):
        await passkeys.finish_sign_in(device.get(await passkeys.begin_sign_in()))


@pytest.mark.asyncio
async def test_disabled_user_cannot_sign_in(
    passkeys: PasskeyService, redis: fakeredis.FakeAsyncRedis, alice: User, device: Authenticator
) -> None:
    await _register(passkeys, alice, device)
    alice.is_active = False

    with pytest.raises(UserInactiveException) as refusal:
        await passkeys.finish_sign_in(device.get(await passkeys.begin_sign_in()))

    assert (refusal.value.status_code, refusal.value.reason) == (403, ErrorReason.USER_INACTIVE)
    assert await session_count(redis) == 0


@pytest.mark.asyncio
async def test_storage_failure_is_not_a_rejection(
    passkeys: PasskeyService,
    repository: FakePasskeyRepository,
    redis_server: fakeredis.FakeServer,
    alice: User,
    device: Authenticator,
) -> None:
    # An outage must never be answered as bad credentials.
    await _register(passkeys, alice, device)

    assertion = device.get(await passkeys.begin_sign_in())
    repository.error = ConnectionError("asyncpg: connection refused")
    with pytest.raises(ConnectionError) as failure:
        await passkeys.finish_sign_in(assertion)
    assert not isinstance(failure.value, APIException)

    repository.error = None
    redis_server.connected = False
    with pytest.raises(RedisConnectionError):
        await passkeys.begin_sign_in()
    with pytest.raises(RedisConnectionError):
        await passkeys.finish_sign_in(device.get({"challenge": _b64(os.urandom(32))}))


# ============ Management ============


@pytest.mark.asyncio
async def test_users_only_see_and_delete_their_own_passkeys(
    passkeys: PasskeyService, repository: FakePasskeyRepository, alice: User, bob: User
) -> None:
    alices = await _register(passkeys, alice, Authenticator())
    bobs = await _register(passkeys, bob, Authenticator())

    assert await passkeys.list_passkeys(alice.id) == [alices]
    with pytest.raises(PasskeyNotFoundException) as refusal:
        await passkeys.delete_passkey(bob.id, alices.id)

    assert (refusal.value.status_code, refusal.value.reason) == (404, ErrorReason.NOT_FOUND)
    assert set(repository.passkeys) == {alices.id, bobs.id}
    await passkeys.delete_passkey(alice.id, alices.id)
    assert await passkeys.list_passkeys(alice.id) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "stored"),
    [(None, "Passkey"), ("", "Passkey"), ("   ", "Passkey"), ("  Laptop  ", "Laptop"), ("x" * 60, "x" * 50)],
)
async def test_passkey_name(passkeys: PasskeyService, alice: User, name: str | None, stored: str) -> None:
    assert (await _register(passkeys, alice, Authenticator(), name)).name == stored


# ============ Settings ============


def test_passkey_setting_defaults_match_the_go_backend() -> None:
    defaults = {name: field.default for name, field in Settings.model_fields.items() if name.startswith("PASSKEY_")}

    assert defaults == {
        "PASSKEY_RP_ID": "localhost",
        "PASSKEY_RP_NAME": "Dexter",
        "PASSKEY_ORIGINS": ["http://localhost:5173"],
        "PASSKEY_CHALLENGE_TTL_SECONDS": 300,
    }


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("PASSKEY_RP_ID", ""),
        ("PASSKEY_RP_ID", "https://example.com"),
        ("PASSKEY_RP_ID", "example.com:8443"),
        ("PASSKEY_RP_NAME", ""),
        ("PASSKEY_ORIGINS", []),
        ("PASSKEY_CHALLENGE_TTL_SECONDS", 0),
    ],
)
def test_malformed_passkey_settings_stop_the_startup(name: str, value: Any) -> None:
    with pytest.raises(ValidationError, match=name):
        Settings(_env_file=None, **{name: value})


def test_complete_passkey_settings_load() -> None:
    config = Settings(_env_file=None, PASSKEY_RP_ID="example.com", PASSKEY_ORIGINS=["https://app.example.com"])

    assert (config.PASSKEY_RP_ID, config.PASSKEY_ORIGINS) == ("example.com", ["https://app.example.com"])


# ============ Over HTTP ============

ALICE = password_user("alice")
CAROL = password_user("carol")
CAROL.wallet_address = "0x" + "c" * 40


@pytest.fixture
def client(redis: fakeredis.FakeAsyncRedis, repository: FakePasskeyRepository) -> Iterator[TestClient]:
    users = FakeUserRepository(ALICE, CAROL)
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(login.router, prefix="/api/v1/auth")
    app.include_router(passkey.router, prefix="/api/v1/auth")
    app.include_router(passkey_routes.router, prefix="/api/v1/passkeys")

    @app.get("/whoami")
    async def whoami(current_user: CurrentUser) -> dict[str, str]:
        return {"id": str(current_user.id)}

    app.dependency_overrides[get_auth_service] = lambda: build_service(redis, users)
    app.dependency_overrides[get_passkey_service] = lambda: _passkey_service(redis, users, repository)
    # One event loop for the whole test, so the in-memory Redis is used from a single loop.
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


def _login(client: TestClient, user: User) -> dict[str, str]:
    """Log in with a password; returns the header that presents the session."""
    response = client.post("/api/v1/auth/login", json={"username": user.username, "password": PASSWORD})
    assert response.status_code == 200, response.text
    token = response.cookies.get(ACCESS_TOKEN_COOKIE_NAME)
    client.cookies.clear()
    return {"Authorization": f"Bearer {token}"}


def _register_over_http(client: TestClient, session: dict[str, str], device: Authenticator, **body: Any) -> Any:
    options = client.post("/api/v1/passkeys/registration/options", headers=session)
    assert options.status_code == 200, options.text
    assert set(options.json()) == {"publicKey"}
    return client.post(
        "/api/v1/passkeys", headers=session, json={"credential": device.create(options.json()["publicKey"])} | body
    )


def test_passkey_flow_over_http(client: TestClient, device: Authenticator) -> None:
    session = _login(client, CAROL)

    # 1. Register: 201 with the passkey, never with credential material.
    created = _register_over_http(client, session, device, name="Phone")
    assert created.status_code == 201
    assert set(created.json()) == {"id", "name", "created_at"}, "last_used_at is absent until the passkey is used"
    assert created.json()["name"] == "Phone"

    # 2. Sign in, without any session: the options name no user, the passkey does.
    options = client.post("/api/v1/auth/passkey/options")
    assert options.status_code == 200
    assert set(options.json()) == {"publicKey"}
    signed_in = client.post("/api/v1/auth/passkey/login", json={"credential": device.get(options.json()["publicKey"])})

    assert signed_in.status_code == 200
    assert signed_in.json() == {"user_id": str(CAROL.id), "wallet_address": "0x" + "c" * 40}
    # The same cookies as every other login, for an ordinary session.
    assert {ACCESS_TOKEN_COOKIE_NAME, REFRESH_TOKEN_COOKIE_NAME} <= set(signed_in.cookies)
    token = signed_in.cookies.get(ACCESS_TOKEN_COOKIE_NAME)
    client.cookies.clear()
    assert client.get("/whoami", headers={"Authorization": f"Bearer {token}"}).json() == {"id": str(CAROL.id)}

    # 3. List: an array of the same shape, now with the last use.
    listed = client.get("/api/v1/passkeys", headers=session)
    assert listed.status_code == 200
    assert [set(item) for item in listed.json()] == [{"id", "name", "created_at", "last_used_at"}]
    assert "public_key" not in listed.text and "credential" not in listed.text

    # 4. Delete: 204, and the passkey no longer signs in.
    deleted = client.delete(f"/api/v1/passkeys/{created.json()['id']}", headers=session)
    assert (deleted.status_code, deleted.content) == (204, b"")
    assert client.get("/api/v1/passkeys", headers=session).json() == []
    options = client.post("/api/v1/auth/passkey/options").json()["publicKey"]
    assert client.post("/api/v1/auth/passkey/login", json={"credential": device.get(options)}).status_code == 401


def test_sign_in_response_leaves_out_a_wallet_the_account_does_not_have(
    client: TestClient, device: Authenticator
) -> None:
    assert _register_over_http(client, _login(client, ALICE), device).status_code == 201

    options = client.post("/api/v1/auth/passkey/options").json()["publicKey"]
    signed_in = client.post("/api/v1/auth/passkey/login", json={"credential": device.get(options)})

    assert signed_in.json() == {"user_id": str(ALICE.id)}


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/api/v1/passkeys/registration/options"),
        ("POST", "/api/v1/passkeys"),
        ("GET", "/api/v1/passkeys"),
        ("DELETE", "/api/v1/passkeys/0198f2b5-10aa-7c55-b0d3-4e6f8a1c2d33"),
    ],
)
def test_managing_passkeys_needs_a_session(client: TestClient, method: str, path: str) -> None:
    response = client.request(method, path, json={"credential": {}})

    assert response.status_code == 401
    assert response.json()["error"]["details"][0]["reason"] == "UNAUTHENTICATED"


def test_refused_ceremonies_over_http(client: TestClient, device: Authenticator, error_body: ErrorBody) -> None:
    session = _login(client, ALICE)
    assert _register_over_http(client, session, device).status_code == 201

    # A sign-in that fails verification: 401, and the cause is not in the answer.
    options = client.post("/api/v1/auth/passkey/options").json()["publicKey"]
    forged = device.get(options, key=ec.generate_private_key(ec.SECP256R1()))
    refused = client.post("/api/v1/auth/passkey/login", json={"credential": forged})
    assert refused.status_code == 401
    assert refused.json() == error_body(401, "UNAUTHENTICATED", "INVALID_CREDENTIALS", "Passkey could not be verified")
    assert {ACCESS_TOKEN_COOKIE_NAME, REFRESH_TOKEN_COOKIE_NAME}.isdisjoint(refused.cookies)

    # Its challenge is used up.
    replayed = client.post("/api/v1/auth/passkey/login", json={"credential": device.get(options)})
    assert replayed.json() == error_body(
        401, "UNAUTHENTICATED", "INVALID_CREDENTIALS", "Passkey challenge expired or already used; start again"
    )

    # A registration from another page: 400.
    elsewhere = _register_over_http(client, session, Authenticator(origin="https://evil.example.net"))
    assert elsewhere.json() == error_body(
        400, "INVALID_ARGUMENT", "INVALID_REQUEST", "Passkey registration could not be verified"
    )

    # The same credential again: 409.
    options = client.post("/api/v1/passkeys/registration/options", headers=session).json()["publicKey"]
    duplicate = device.create(options, credential_id=next(iter(device.credentials)))
    conflict = client.post("/api/v1/passkeys", headers=session, json={"credential": duplicate})
    assert conflict.json() == error_body(409, "ALREADY_EXISTS", "ALREADY_EXISTS", "This passkey is already registered")


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({}, id="no-credential"),
        pytest.param({"credential": "text"}, id="credential-that-is-not-an-object"),
        pytest.param({"credential": {}}, id="credential-that-is-not-a-webauthn-response"),
        pytest.param({"credential": {}, "name": "x" * 51}, id="name-longer-than-50-characters"),
    ],
)
def test_malformed_requests_are_bad_requests(client: TestClient, body: dict[str, Any]) -> None:
    session = _login(client, ALICE)

    registration = client.post("/api/v1/passkeys", headers=session, json=body)
    assert registration.status_code == 400
    assert registration.json()["error"]["details"][0]["reason"] == "INVALID_REQUEST"
    if "name" not in body:
        sign_in = client.post("/api/v1/auth/passkey/login", json=body)
        assert sign_in.status_code == 400

    unknown = client.delete(f"/api/v1/passkeys/{uuid.uuid7()}", headers=session)
    assert (unknown.status_code, unknown.json()["error"]["details"][0]["reason"]) == (404, "NOT_FOUND")
    assert client.delete("/api/v1/passkeys/not-a-uuid", headers=session).status_code == 400


def test_storage_failure_over_http_is_a_server_error(
    client: TestClient, repository: FakePasskeyRepository, device: Authenticator, error_body: ErrorBody
) -> None:
    assert _register_over_http(client, _login(client, ALICE), device).status_code == 201
    options = client.post("/api/v1/auth/passkey/options").json()["publicKey"]
    repository.error = ConnectionError("asyncpg: connection refused (10.0.0.5:5432)")

    response = client.post("/api/v1/auth/passkey/login", json={"credential": device.get(options)})

    assert response.status_code == 500
    assert response.json() == error_body(500, "INTERNAL", "INTERNAL_ERROR", "Internal server error")
