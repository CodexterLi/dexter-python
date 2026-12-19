"""Stand-ins and small helpers shared by the auth tests."""

import time
import uuid
from typing import Any

import bcrypt
import jwt
from eth_account import Account
from eth_account.messages import encode_defunct
from eth_account.signers.local import LocalAccount
from fakeredis import FakeAsyncRedis

from app.config.settings import settings
from app.db.redis_keys import SessionKeys
from services.auth.models.user import User
from services.auth.security.tokens import TokenSigner
from services.auth.services import AuthService

# Lifetimes the `auth_settings` fixture pins.
ACCESS_TOKEN_MINUTES = 15
REFRESH_TOKEN_DAYS = 1
NONCE_TTL_SECONDS = 300

PASSWORD = "correct horse battery staple"
# A cheap bcrypt cost keeps password logins fast; the cost is read from the hash when verifying.
PASSWORD_HASH = bcrypt.hashpw(PASSWORD.encode(), bcrypt.gensalt(rounds=4)).decode()


def password_user(username: str, *, is_active: bool = True) -> User:
    """A user who logs in with PASSWORD."""
    return User(id=uuid.uuid7(), username=username, hashed_password=PASSWORD_HASH, is_active=is_active)


class FakeUserRepository:
    """In-memory stand-in for UserRepository."""

    def __init__(self, *users: User) -> None:
        self.users = {user.id: user for user in users}

    async def get_by_id(self, user_id: uuid.UUID) -> User | None:
        return self.users.get(user_id)

    async def get_by_username(self, username: str) -> User | None:
        return next((user for user in self.users.values() if user.username == username), None)

    async def get_by_wallet_address(self, wallet_address: str) -> User | None:
        address = wallet_address.lower()
        return next((user for user in self.users.values() if user.wallet_address == address), None)

    async def create_wallet_user(self, wallet_address: str) -> User:
        address = wallet_address.lower()
        user = User(id=uuid.uuid7(), username=f"{address[:6]}...{address[-4:]}", wallet_address=address, is_active=True)
        self.users[user.id] = user
        return user

    async def update_last_login(self, user_id: uuid.UUID) -> None:
        return None


def build_service(redis: FakeAsyncRedis, users: FakeUserRepository) -> AuthService:
    """An AuthService on an in-memory Redis and user repository."""
    service = AuthService(db=None, redis=redis)  # the repository below replaces every use of the session
    service.user_repository = users
    return service


def new_wallet() -> LocalAccount:
    """A throwaway wallet; `.address` is its address in the mixed-case form wallets display."""
    return Account.create()


def sign_message(wallet: LocalAccount, message: str) -> str:
    """Sign a message the way a wallet's personal_sign does (EIP-191)."""
    signature = Account.sign_message(encode_defunct(text=message), wallet.key).signature
    return "0x" + signature.hex().removeprefix("0x")


def claims_of(token: str) -> dict[str, Any]:
    """Decode the payload of a token without verifying it."""
    return jwt.decode(token, options={"verify_signature": False})


def foreign_token(signer: TokenSigner, user_id: uuid.UUID, token_type: str, **extra: Any) -> str:
    """A valid token of this issuer signed with another key, as another backend would issue it."""
    now = int(time.time())
    claims = {"iss": settings.JWT_ISSUER, "sub": str(user_id), "iat": now, "exp": now + 300, "token_type": token_type}
    return signer.sign(claims | extra)


async def session_count(redis: FakeAsyncRedis) -> int:
    """How many sessions are stored."""
    return len(await redis.keys(SessionKeys.session_prefix() + "*"))
