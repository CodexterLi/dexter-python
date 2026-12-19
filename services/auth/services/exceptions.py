"""
Authentication domain exceptions
"""

from app.core.errors import ErrorReason
from app.core.exceptions import (
    APIException,
    BadRequestException,
    ForbiddenException,
    NotFoundException,
    UnauthorizedException,
)


class InvalidTokenException(UnauthorizedException):
    """The token is forged, expired, of the wrong type, or its session has ended (401, INVALID_TOKEN)."""

    def __init__(self, message: str = "Invalid token") -> None:
        super().__init__(message=message, reason=ErrorReason.INVALID_TOKEN)


class UserInactiveException(ForbiddenException):
    """The account exists but has been disabled (403, USER_INACTIVE)."""

    def __init__(self) -> None:
        super().__init__(message="User is inactive", reason=ErrorReason.USER_INACTIVE)


class InvalidWalletAddressException(BadRequestException):
    """The wallet address is not a 20-byte hex address (400, INVALID_REQUEST)."""

    def __init__(self) -> None:
        super().__init__(message="wallet_address is not a valid EVM address")


class InvalidCredentialsException(APIException):
    """A login was refused (401, INVALID_CREDENTIALS); the message tells a developer which check failed."""

    def __init__(self, message: str = "Invalid credentials") -> None:
        super().__init__(message=message, reason=ErrorReason.INVALID_CREDENTIALS)


class SignInMessageExpiredException(InvalidCredentialsException):
    """The sign-in message expired, was already answered, or was never issued."""

    def __init__(self) -> None:
        super().__init__("Sign-in message expired or already used; request a new one")


class SignInMessageMismatchException(InvalidCredentialsException):
    """The submitted text is not the sign-in message this service issued to that wallet."""

    def __init__(self) -> None:
        super().__init__("Sign-in message is not the one issued to this wallet")


class SignatureMismatchException(InvalidCredentialsException):
    """The signature was not made by the wallet, or not over the submitted message."""

    def __init__(self) -> None:
        super().__init__("Signature does not match the wallet")


class PasskeyRegistrationExpiredException(BadRequestException):
    """The registration challenge expired, was already answered, or was never issued (400, INVALID_REQUEST)."""

    def __init__(self) -> None:
        super().__init__("Passkey registration expired or already completed; start again")


class PasskeyRegistrationRejectedException(BadRequestException):
    """The registration response failed verification (400, INVALID_REQUEST); the cause is only in the log."""

    def __init__(self) -> None:
        super().__init__("Passkey registration could not be verified")


class PasskeyNotFoundException(NotFoundException):
    """The user has no such passkey (404, NOT_FOUND)."""

    def __init__(self) -> None:
        super().__init__("Passkey not found")


class PasskeySignInExpiredException(InvalidCredentialsException):
    """The sign-in challenge expired, was already answered, or was never issued."""

    def __init__(self) -> None:
        super().__init__("Passkey challenge expired or already used; start again")


class PasskeyRejectedException(InvalidCredentialsException):
    """The assertion failed verification; the cause is only in the log."""

    def __init__(self) -> None:
        super().__init__("Passkey could not be verified")


class SessionNotFoundException(Exception):
    """The session expired, was logged out or revoked."""


class RefreshTokenReusedException(Exception):
    """A refresh token that had already been exchanged was presented again.

    The session is revoked when this happens.
    """


class OAuthException(Exception):
    """A refusal in the vocabulary of OAuth (RFC 6749 sections 4.1.2.1 and 5.2, RFC 8707).

    The code is what a client branches on; the description tells its developer
    what was wrong. It is not an APIException: the OAuth endpoints answer in the
    formats OAuth clients parse, not in the API's error body.
    """

    INVALID_REQUEST = "invalid_request"
    INVALID_CLIENT = "invalid_client"
    INVALID_GRANT = "invalid_grant"
    INVALID_SCOPE = "invalid_scope"
    INVALID_TARGET = "invalid_target"
    UNSUPPORTED_GRANT_TYPE = "unsupported_grant_type"
    UNSUPPORTED_RESPONSE_TYPE = "unsupported_response_type"
    ACCESS_DENIED = "access_denied"
    TEMPORARILY_UNAVAILABLE = "temporarily_unavailable"

    def __init__(self, code: str, description: str) -> None:
        self.code = code
        self.description = description
        super().__init__(f"{code}: {description}")

    @classmethod
    def invalid_client(cls, description: str) -> "OAuthException":
        return cls(cls.INVALID_CLIENT, description)


class OAuthRedirectException(Exception):
    """A refusal the client must be told about: the browser is sent back to it with the error.

    Only ever raised once the redirect URI is known to belong to the client.
    """

    def __init__(self, url: str, error: OAuthException) -> None:
        self.url = url  # the client's redirect URI with the error parameters added
        self.error = error
        super().__init__(str(error))


class ClientUnavailableException(Exception):
    """An OAuth client's metadata document could not be fetched right now.

    Unlike a document that is wrong, the same request may succeed later.
    """
