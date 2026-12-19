"""The auth service's models. Base's metadata is what its migrations compare with the database."""

from services.auth.models.api_key import ApiKey
from services.auth.models.base import Base
from services.auth.models.passkey import Passkey
from services.auth.models.user import User

__all__ = [
    "ApiKey",
    "Base",
    "Passkey",
    "User",
]
