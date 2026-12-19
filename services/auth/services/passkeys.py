"""
Passkeys (WebAuthn)

A passkey is an additional way to sign in to an existing account: a credential
created by the user's device, bound to this site, that signs a challenge. The
ceremonies are verified with py_webauthn; this module keeps their state and
decides who is logged in.
"""

import json
from datetime import timedelta
from typing import Any
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession
from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import (
    base64url_to_bytes,
    bytes_to_base64url,
    options_to_json_dict,
    parse_authentication_credential_json,
    parse_client_data_json,
    parse_registration_credential_json,
)
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from app.core.exceptions import BadRequestException
from app.core.logging import logger
from app.core.time import utc_now
from services.auth.config import settings
from services.auth.models.passkey import PASSKEY_NAME_MAX_LENGTH, Passkey
from services.auth.models.user import User
from services.auth.repositories.passkey_repository import PasskeyRepository
from services.auth.repositories.user_repository import UserRepository
from services.auth.services.challenges import CHALLENGE_PASSKEY_REGISTRATION, CHALLENGE_PASSKEY_SIGN_IN, ChallengeStore
from services.auth.services.exceptions import (
    PasskeyNotFoundException,
    PasskeyRegistrationExpiredException,
    PasskeyRegistrationRejectedException,
    PasskeyRejectedException,
    PasskeySignInExpiredException,
    UserInactiveException,
)
from services.auth.services.service import AuthService

DEFAULT_PASSKEY_NAME = "Passkey"


class PasskeyService:
    """Registers passkeys for signed-in users and signs users in with them."""

    def __init__(self, db: AsyncSession, redis: Redis, auth_service: AuthService):
        self.db = db
        self.user_repository = UserRepository(db)
        self.passkey_repository = PasskeyRepository(db)
        # The challenge of each ceremony, until it is answered or expires.
        self.challenges = ChallengeStore(redis)
        # Starts the session of a sign-in: the same path every other login takes.
        self.auth_service = auth_service

    # ============ Registration ============

    async def begin_registration(self, user: User) -> dict[str, Any]:
        """
        Return the WebAuthn options for creating a passkey for a signed-in user.

        A discoverable credential is required, because signing in names no user:
        the authenticator has to remember who the passkey belongs to. The
        credentials the user already has are excluded, so one authenticator does
        not register twice.
        """
        _require_active(user)
        existing = await self.passkey_repository.list_by_user_id(user.id)

        options = generate_registration_options(
            rp_id=settings.PASSKEY_RP_ID,
            rp_name=settings.PASSKEY_RP_NAME,
            # The user handle the authenticator stores and returns at sign-in: the user ID's 16 bytes.
            user_id=user.id.bytes,
            user_name=user.username,
            user_display_name=user.username,
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.REQUIRED,
                require_resident_key=True,
                user_verification=UserVerificationRequirement.PREFERRED,
            ),
            exclude_credentials=[PublicKeyCredentialDescriptor(id=passkey.credential_id) for passkey in existing],
        )

        state = json.dumps({"user_id": str(user.id)})
        await self.challenges.put(
            CHALLENGE_PASSKEY_REGISTRATION, bytes_to_base64url(options.challenge), state, _challenge_ttl()
        )
        return options_to_json_dict(options)

    async def finish_registration(self, user: User, name: str | None, credential: dict[str, Any]) -> Passkey:
        """
        Verify the browser's registration response and store the new passkey.

        Raises:
            BadRequestException: the body is not a WebAuthn registration response.
            PasskeyRegistrationExpiredException: the challenge expired or was already answered.
            PasskeyRegistrationRejectedException: the response failed verification.
            ConflictException: the credential is already registered.
        """
        try:
            parsed = parse_registration_credential_json(credential)
            challenge = parse_client_data_json(parsed.response.client_data_json).challenge
        except Exception:
            raise BadRequestException("credential is not a WebAuthn registration response") from None

        # 1. The challenge must be one this service issued and nobody answered yet. Taking
        # it removes it: a response can be submitted once, right or wrong.
        state = await self.challenges.take(CHALLENGE_PASSKEY_REGISTRATION, bytes_to_base64url(challenge))
        if state is None:
            raise PasskeyRegistrationExpiredException()
        _require_active(user)

        # 2. It must have been issued to this user, and the response must verify:
        # the challenge, the page's origin, the relying party and the attestation.
        try:
            if json.loads(state)["user_id"] != str(user.id):
                raise ValueError("challenge was issued to another user")
            verified = verify_registration_response(
                credential=parsed,
                expected_challenge=challenge,
                expected_rp_id=settings.PASSKEY_RP_ID,
                expected_origin=settings.PASSKEY_ORIGINS,
            )
        except Exception as e:
            logger.warning(f"Passkey registration rejected, user_id={user.id}: {e}")
            raise PasskeyRegistrationRejectedException() from None

        # 3. Store the credential record whole: sign-in needs the public key and the counter.
        passkey = Passkey(
            user_id=user.id,
            name=_passkey_name(name),
            credential_id=verified.credential_id,
            credential={
                "id": bytes_to_base64url(verified.credential_id),
                "public_key": bytes_to_base64url(verified.credential_public_key),
                "sign_count": verified.sign_count,
                "aaguid": verified.aaguid,
                "format": _plain(verified.fmt),
                "device_type": _plain(verified.credential_device_type),
                "backed_up": verified.credential_backed_up,
                "user_verified": verified.user_verified,
                "transports": [_plain(transport) for transport in parsed.response.transports or []],
            },
        )
        created = await self.passkey_repository.create(passkey)
        await self.db.commit()
        return created

    # ============ Management ============

    async def list_passkeys(self, user_id: UUID) -> list[Passkey]:
        """List the passkeys of a user, newest first."""
        return await self.passkey_repository.list_by_user_id(user_id)

    async def delete_passkey(self, user_id: UUID, passkey_id: UUID) -> None:
        """Delete one of a user's passkeys.

        Raises:
            PasskeyNotFoundException: the user has no such passkey.
        """
        deleted = await self.passkey_repository.delete(passkey_id, user_id)
        await self.db.commit()
        if not deleted:
            raise PasskeyNotFoundException()

    # ============ Sign-in ============

    async def begin_sign_in(self) -> dict[str, Any]:
        """Return the WebAuthn options for signing in with whichever passkey the user picks."""
        options = generate_authentication_options(
            rp_id=settings.PASSKEY_RP_ID,
            user_verification=UserVerificationRequirement.PREFERRED,
        )
        await self.challenges.put(
            CHALLENGE_PASSKEY_SIGN_IN, bytes_to_base64url(options.challenge), "{}", _challenge_ttl()
        )
        return options_to_json_dict(options)

    async def finish_sign_in(self, credential: dict[str, Any]) -> tuple[User, dict[str, Any]]:
        """
        Verify the browser's assertion and log its user in.

        Returns:
            (user, tokens) of a new session.

        Raises:
            BadRequestException: the body is not a WebAuthn authentication response.
            PasskeySignInExpiredException: the challenge expired or was already answered.
            PasskeyRejectedException: the assertion failed verification.
            UserInactiveException: the passkey's user has been disabled.
        """
        try:
            parsed = parse_authentication_credential_json(credential)
            challenge = parse_client_data_json(parsed.response.client_data_json).challenge
        except Exception:
            raise BadRequestException("credential is not a WebAuthn authentication response") from None

        # 1. The challenge must be one this service issued and nobody answered yet.
        state = await self.challenges.take(CHALLENGE_PASSKEY_SIGN_IN, bytes_to_base64url(challenge))
        if state is None:
            raise PasskeySignInExpiredException()

        # 2. The credential names the passkey, the passkey its user. A failure to
        # reach the database propagates: it must never be answered as bad credentials.
        passkey = await self.passkey_repository.get_by_credential_id(parsed.raw_id)
        user = await self.user_repository.get_by_id(passkey.user_id) if passkey else None
        if passkey is None or user is None:
            logger.warning("Passkey sign-in rejected: unknown credential")
            raise PasskeyRejectedException()

        # 3. The assertion must verify against the stored public key: the challenge, the
        # page's origin, the relying party, the signature, and a counter that moved forward.
        try:
            if parsed.response.user_handle != user.id.bytes:
                raise ValueError("user handle does not name the user of the passkey")
            verified = verify_authentication_response(
                credential=parsed,
                expected_challenge=challenge,
                expected_rp_id=settings.PASSKEY_RP_ID,
                expected_origin=settings.PASSKEY_ORIGINS,
                credential_public_key=base64url_to_bytes(passkey.credential["public_key"]),
                credential_current_sign_count=passkey.credential["sign_count"],
            )
        except Exception as e:
            logger.warning(f"Passkey sign-in rejected, user_id={user.id}, passkey_id={passkey.id}: {e}")
            raise PasskeyRejectedException() from None

        if not user.is_active:
            raise UserInactiveException()

        # 4. Keep the record current (counter and flags) and note the use.
        record = passkey.credential | {
            "sign_count": verified.new_sign_count,
            "device_type": _plain(verified.credential_device_type),
            "backed_up": verified.credential_backed_up,
            "user_verified": verified.user_verified,
        }
        await self.passkey_repository.update_usage(passkey.id, record, utc_now())
        await self.db.commit()

        # 5. Start an ordinary session, as every other login does.
        logger.info(f"User {user.id} logged in with a passkey")
        tokens = await self.auth_service.start_session(user)
        await self.user_repository.update_last_login(user.id)
        return user, tokens


def _require_active(user: User) -> None:
    if not user.is_active:
        raise UserInactiveException()


def _challenge_ttl() -> timedelta:
    return timedelta(seconds=settings.PASSKEY_CHALLENGE_TTL_SECONDS)


def _plain(value: Any) -> str:
    """Return an enum member of the WebAuthn library, or a plain string, as the text to store."""
    return str(getattr(value, "value", value))


def _passkey_name(name: str | None) -> str:
    """Return the label to store: trimmed, capped, and never empty."""
    name = (name or "").strip()
    return name[:PASSKEY_NAME_MAX_LENGTH] if name else DEFAULT_PASSKEY_NAME
