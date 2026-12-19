"""
Authentication service layer.

Business logic for user authentication: password login, wallet login (Sign-In
with Ethereum), the sessions tokens belong to, API Key management.
"""

import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

import jwt
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import logger
from app.core.security.jwt import CLAIM_AUDIENCE, CLAIM_CLIENT_ID, CLAIM_SCOPE
from app.core.time import utc_now
from services.auth.config import settings
from services.auth.models.api_key import ApiKey
from services.auth.models.user import User
from services.auth.repositories.api_key_repository import ApiKeyRepository
from services.auth.repositories.user_repository import UserRepository
from services.auth.schemas import UserCreate
from services.auth.security import (
    TOKEN_TYPE_ACCESS,
    TOKEN_TYPE_REFRESH,
    SignInMessage,
    TokenClaims,
    checksum_address,
    generate_api_key,
    generate_api_secret,
    generate_nonce,
    generate_totp_secret,
    get_totp_uri,
    hash_secret,
    issue_token,
    sign_in_nonce,
    verify_password,
    verify_secret,
    verify_token,
    verify_totp,
    verify_wallet_signature,
)
from services.auth.services.challenges import CHALLENGE_WALLET_SIGN_IN, ChallengeStore
from services.auth.services.exceptions import (
    InvalidTokenException,
    InvalidWalletAddressException,
    RefreshTokenReusedException,
    SessionNotFoundException,
    SignatureMismatchException,
    SignInMessageExpiredException,
    SignInMessageMismatchException,
)
from services.auth.services.sessions import Session, SessionStore


@dataclass(frozen=True)
class TokenProfile:
    """What kind of tokens a session is issued.

    The default is a browser session. An OAuth grant (services.auth.services.oauth)
    is a session too, with token types of its own and the claims that tie its
    tokens to one client and one audience.
    """

    access_type: str = TOKEN_TYPE_ACCESS
    refresh_type: str = TOKEN_TYPE_REFRESH
    audience: str | None = None
    client_id: str | None = None
    scope: str | None = None


SESSION_TOKENS = TokenProfile()


class AuthService:
    """Authentication service."""

    def __init__(self, db: AsyncSession, redis: Redis):
        self.db = db
        self.user_repository = UserRepository(db)
        self.api_key_repository = ApiKeyRepository(db)
        # One session per login; a token this service signed is only valid while its session is.
        self.sessions = SessionStore(redis)
        # The wallet sign-in messages issued and not yet answered.
        self.challenges = ChallengeStore(redis)

    # ============ Password login ============

    async def register_user(self, user_data: UserCreate) -> User:
        """Register a new user."""
        return await self.user_repository.create_user(user_data)

    async def get_user_by_username(self, username: str) -> User | None:
        """Get a user by username."""
        return await self.user_repository.get_by_username(username)

    async def authenticate_user(self, username: str, password: str) -> User | None:
        """Verify user credentials."""
        user = await self.user_repository.get_by_username(username)
        if not user or not user.hashed_password:
            return None
        if not verify_password(password, user.hashed_password):
            return None
        return user

    async def login(self, username: str, password: str, totp_code: str | None = None) -> tuple[User, dict[str, Any]]:
        """User login."""
        user = await self.authenticate_user(username, password)
        if not user:
            raise ValueError("Invalid username or password")

        if not user.is_active:
            raise ValueError("User account is inactive")

        if user.totp_enabled:
            if not totp_code:
                raise ValueError("TOTP code required")
            if user.totp_secret is None or not verify_totp(user.totp_secret, totp_code):
                raise ValueError("Invalid TOTP code")

        logger.info(f"User {user.username} logged in")
        tokens = await self.start_session(user)
        await self.user_repository.update_last_login(user.id)
        return user, tokens

    # ============ Wallet login ============

    async def get_wallet_nonce(self, wallet_address: str) -> tuple[str, str]:
        """
        Issue the Sign-In with Ethereum message a wallet must sign to log in.

        The message is remembered under its nonce until it is signed and returned,
        or the nonce expires. Building it here rather than in the client means the
        client cannot choose what the user signs.

        Returns:
            (nonce, message): the single-use nonce and the message to sign.

        Raises:
            InvalidWalletAddressException: the address is malformed.
        """
        address = _checksum_address(wallet_address)
        nonce = generate_nonce()
        now = utc_now()
        ttl = timedelta(seconds=settings.SIWE_NONCE_TTL_SECONDS)
        message = SignInMessage(
            domain=settings.SIWE_DOMAIN,
            address=address,
            statement=settings.SIWE_STATEMENT,
            uri=settings.SIWE_URI,
            chain_id=settings.SIWE_CHAIN_ID,
            nonce=nonce,
            issued_at=now,
            expires_at=now + ttl,
        ).render()

        await self.challenges.put(CHALLENGE_WALLET_SIGN_IN, nonce, message, ttl)
        return nonce, message

    async def wallet_login(self, wallet_address: str, signature: str, message: str) -> tuple[User, dict[str, Any]]:
        """
        Wallet login with a signed sign-in message, auto-registering new wallets.

        Returns:
            (user, tokens)

        Raises:
            InvalidWalletAddressException: the address is malformed.
            InvalidCredentialsException: the message or the signature is refused.
        """
        # 1. Verify that the wallet signed the message this service issued to it
        address = await self._verify_sign_in(wallet_address, signature, message)
        addr = address.lower()

        # 2. Find or create the user
        user = await self.user_repository.get_by_wallet_address(addr)
        if not user:
            user = await self.user_repository.create_wallet_user(addr)

        if not user.is_active:
            raise ValueError("User account is inactive")

        # 3. Start a session and issue its tokens
        logger.info(f"Wallet user {addr} logged in")
        tokens = await self.start_session(user)
        await self.user_repository.update_last_login(user.id)
        return user, tokens

    async def _verify_sign_in(self, wallet_address: str, signature: str, message: str) -> str:
        """Check a signed sign-in message and return the wallet address in checksum form."""
        address = _checksum_address(wallet_address)

        # 1. The message must be one this service issued and nobody answered yet.
        # Taking it removes it: a nonce is good for one attempt, right or wrong, so a
        # captured signature cannot be replayed and a nonce cannot be guessed at.
        nonce = sign_in_nonce(message)
        if nonce is None or not _is_well_formed(message):
            raise SignInMessageMismatchException()
        issued = await self.challenges.take(CHALLENGE_WALLET_SIGN_IN, nonce)
        if issued is None:
            raise SignInMessageExpiredException()

        # 2. It must be exactly what was issued, for exactly this address. The
        # issued message names the address, so comparing the text covers both.
        if issued != message or f"\n{address}\n" not in message:
            raise SignInMessageMismatchException()

        # 3. The wallet must have signed it.
        if not verify_wallet_signature(address, message, signature):
            raise SignatureMismatchException()
        return address

    # ============ API Key management ============

    async def create_api_key(self, user_id: UUID, name: str, expires_in: int | None = None) -> tuple[ApiKey, str]:
        """
        Create an API Key.

        Returns:
            (api_key, plain_secret): the plaintext secret is returned only once.
        """
        key = generate_api_key()
        secret = generate_api_secret()
        secret_hashed = hash_secret(secret)

        now = utc_now()

        ak = ApiKey(
            user_id=user_id,
            name=name,
            key=key,
            secret_hash=secret_hashed,
            is_active=True,
            created_at=now,
            updated_at=now,
        )

        if expires_in:
            ak.expires_at = now + timedelta(seconds=expires_in)

        ak = await self.api_key_repository.create(ak)
        return ak, secret

    async def authenticate_api_key(self, key: str, secret: str) -> User:
        """
        Authenticate with API Key + Secret and return the owning user.

        Raises:
            ValueError: authentication failed.
        """
        ak = await self.api_key_repository.get_by_key(key)
        if not ak:
            raise ValueError("Invalid API key")

        # Check expiration (both sides are timezone-aware, so this compares instants)
        if ak.expires_at and ak.expires_at < utc_now():
            raise ValueError("API key has expired")

        # Verify the secret
        if not verify_secret(secret, ak.secret_hash):
            raise ValueError("Invalid API secret")

        # Update last-used timestamp
        await self.api_key_repository.update_last_used(ak.id)

        # Load the user
        user = await self.user_repository.get_by_id(ak.user_id)
        if not user or not user.is_active:
            raise ValueError("User not found or inactive")

        return user

    async def list_api_keys(self, user_id: UUID) -> list[ApiKey]:
        """List all API Keys of a user."""
        return await self.api_key_repository.list_by_user_id(user_id)

    async def revoke_api_key(self, api_key_id: UUID, user_id: UUID) -> bool:
        """Revoke an API Key."""
        return await self.api_key_repository.revoke(api_key_id, user_id)

    async def delete_api_key(self, api_key_id: UUID, user_id: UUID) -> bool:
        """Delete an API Key."""
        return await self.api_key_repository.delete_key(api_key_id, user_id)

    # ============ Sessions and tokens ============

    async def authenticate(
        self, access_token: str, *, token_type: str = TOKEN_TYPE_ACCESS, audience: str | None = None
    ) -> User:
        """
        Return the user an access token identifies.

        A token this service signed is only as good as its session, which is how
        logout and revocation take effect before the token expires. A session
        token signed with another trusted key has no session here: it stands on
        its signature until it expires, which is why access tokens are kept
        short-lived. The tokens of an OAuth grant (`token_type`, `audience`) are
        only ever this service's own, so they always need their session.

        Raises:
            InvalidTokenException: the token is invalid, its session has ended, or
                its user does not exist. A failure to reach the session store is
                not one of these: it propagates, so an outage is never answered
                as bad credentials.
        """
        claims = _verify(access_token, token_type, audience=audience)
        if claims.local or token_type != TOKEN_TYPE_ACCESS:
            if claims.session_id is None:
                raise InvalidTokenException()
            session = await self.sessions.get(claims.session_id)
            # A session only vouches for its own user.
            if session is None or session.user_id != claims.user_id:
                raise InvalidTokenException()

        user = await self.user_repository.get_by_id(claims.user_id)
        if not user:
            raise InvalidTokenException()
        return user

    async def refresh_tokens(self, refresh_token: str) -> tuple[User, dict[str, Any]]:
        """
        Exchange a valid refresh token for new tokens of the same session.

        Refresh tokens are single use: the exchange replaces the refresh token the
        session accepts. A refresh token that comes back after it was exchanged
        means it was copied, so the whole session is revoked.

        Raises:
            InvalidTokenException: the token is invalid, already exchanged, names no
                session of this service, or its user is missing or inactive.
        """
        # 1. Validate the refresh token. It must name one of this service's sessions.
        claims = _verify(refresh_token, TOKEN_TYPE_REFRESH, message="Invalid refresh token")
        # 2. Exchange it for the next tokens of its session.
        return await self.continue_session(claims)

    async def continue_session(
        self, claims: TokenClaims, profile: TokenProfile = SESSION_TOKENS
    ) -> tuple[User, dict[str, Any]]:
        """
        Exchange a verified refresh token for the next tokens of its session.

        The single-use rule every refresh token is under, whatever kind of
        session it belongs to: `profile` only decides what the new tokens look like.

        Raises:
            InvalidTokenException: the token names no session of this service, was
                already exchanged, or its user is missing or inactive.
        """
        if claims.session_id is None or claims.token_id is None:
            raise InvalidTokenException("Invalid refresh token")

        # 1. The user must still exist and be active.
        user = await self.user_repository.get_by_id(claims.user_id)
        if not user or not user.is_active:
            raise InvalidTokenException("Invalid refresh token")

        # 2. Exchange the refresh token: only the one the session currently accepts passes.
        try:
            refresh_id = await self.sessions.rotate(
                claims.session_id, claims.user_id, claims.token_id, _new_token_id(), _refresh_lifetime()
            )
        except SessionNotFoundException:
            raise InvalidTokenException("Invalid refresh token") from None
        except RefreshTokenReusedException:
            logger.warning(
                f"Refresh token reused; session revoked, user_id={claims.user_id}, session_id={claims.session_id}"
            )
            raise InvalidTokenException("Invalid refresh token") from None

        # 3. Issue the new access and refresh tokens of the same session.
        return user, self._issue_tokens(user, claims.session_id, refresh_id, profile)

    async def logout(self, access_token: str | None, refresh_token: str | None) -> None:
        """
        End the session the given tokens belong to, which invalidates both at once.

        Either token may be missing, expired or invalid: logging out is always
        possible, and tokens that name no session of this service are ignored.
        """
        for token, token_type in ((refresh_token, TOKEN_TYPE_REFRESH), (access_token, TOKEN_TYPE_ACCESS)):
            if not token:
                continue
            try:
                claims = _verify(token, token_type)
            except InvalidTokenException:
                # An expired or forged token names no session that can be trusted.
                continue
            if claims.session_id is not None:
                await self.sessions.delete(claims.user_id, claims.session_id)

    async def revoke_sessions(self, user_id: UUID) -> None:
        """End every session of a user: "log out everywhere", or the reaction to a compromised account."""
        await self.sessions.delete_by_user(user_id)

    async def start_session(self, user: User, profile: TokenProfile = SESSION_TOKENS) -> dict[str, Any]:
        """Open a session for a user who just proved their identity and issue its first tokens.

        The one path every way of logging in takes, so every token belongs to a
        session. An OAuth grant takes it too, with a `profile` of its own: that
        is what makes "log out everywhere" end grants as well.
        """
        session = Session(id=uuid.uuid7(), user_id=user.id, refresh_id=_new_token_id())
        await self.sessions.create(session, _refresh_lifetime())
        return self._issue_tokens(user, session.id, session.refresh_id, profile)

    def _issue_tokens(
        self, user: User, session_id: UUID, refresh_id: str, profile: TokenProfile = SESSION_TOKENS
    ) -> dict[str, Any]:
        """Create the access and refresh tokens of a session.

        The subject is the user ID: it is what every service, in any language,
        identifies the user by, and unlike a username it never changes. Both
        tokens name the session; `refresh_id` is the ID the session accepts,
        carried by the refresh token.
        """
        subject = str(user.id)
        claims = {CLAIM_AUDIENCE: profile.audience, CLAIM_CLIENT_ID: profile.client_id, CLAIM_SCOPE: profile.scope}
        access_token = issue_token(
            subject,
            profile.access_type,
            timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES),
            session_id=session_id,
            claims=claims,
        )
        refresh_token = issue_token(
            subject,
            profile.refresh_type,
            _refresh_lifetime(),
            session_id=session_id,
            token_id=refresh_id,
            claims=claims,
        )

        return {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "expires_in": settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        }

    # ============ TOTP ============

    async def setup_totp(self, user_id: UUID, username: str) -> dict[str, Any]:
        """Set up TOTP two-factor authentication."""
        secret = generate_totp_secret()
        uri = get_totp_uri(secret, username)
        await self.user_repository.setup_totp(user_id, secret)
        return {"secret": secret, "uri": uri}

    async def verify_and_enable_totp(self, user_id: UUID, totp_secret: str | None, totp_code: str) -> User:
        """Verify the code and enable TOTP."""
        if not totp_secret:
            raise ValueError("TOTP secret is not set")
        if not verify_totp(totp_secret, totp_code):
            raise ValueError("Invalid or expired TOTP code")
        return await self.user_repository.enable_totp(user_id)

    async def disable_totp(self, user_id: UUID, totp_enabled: bool) -> User:
        """Disable TOTP."""
        if not totp_enabled:
            raise ValueError("Two-factor authentication is not enabled")
        return await self.user_repository.disable_totp(user_id)


def _verify(token: str, token_type: str, *, audience: str | None = None, message: str = "Invalid token") -> TokenClaims:
    """Verify a token of the expected type, turning every rejection into InvalidTokenException."""
    try:
        return verify_token(token, expected_type=token_type, audience=audience)
    except jwt.InvalidTokenError:
        raise InvalidTokenException(message) from None


def _refresh_lifetime() -> timedelta:
    """Lifetime of a refresh token, and of a session that is not refreshed."""
    return timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)


def _new_token_id() -> str:
    """Return a new refresh token ID ("jti")."""
    return str(uuid.uuid7())


def _checksum_address(wallet_address: str) -> str:
    try:
        return checksum_address(wallet_address)
    except ValueError:
        raise InvalidWalletAddressException() from None


def _is_well_formed(text: str) -> bool:
    """Report whether a client-supplied string can be encoded; a lone surrogate from a JSON escape cannot."""
    try:
        text.encode()
    except UnicodeEncodeError:
        return False
    return True
