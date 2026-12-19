"""
Authentication schemas
"""

from services.auth.schemas.api_key import (
    ApiKeyResponse,
    CreateApiKeyRequest,
    CreateApiKeyResponse,
)
from services.auth.schemas.login import LoginRequest, TokenResponse
from services.auth.schemas.passkey import (
    PasskeyLoginResponse,
    PasskeyOptionsResponse,
    PasskeyResponse,
    PasskeySignInRequest,
    RegisterPasskeyRequest,
)
from services.auth.schemas.totp import TOTPSetupResponse, TOTPVerifyRequest
from services.auth.schemas.user import UserCreate, UserResponse
from services.auth.schemas.wallet import (
    WalletLoginRequest,
    WalletLoginResponse,
    WalletNonceRequest,
    WalletNonceResponse,
)

__all__ = [
    "ApiKeyResponse",
    "CreateApiKeyRequest",
    "CreateApiKeyResponse",
    "LoginRequest",
    "PasskeyLoginResponse",
    "PasskeyOptionsResponse",
    "PasskeyResponse",
    "PasskeySignInRequest",
    "RegisterPasskeyRequest",
    "TOTPSetupResponse",
    "TOTPVerifyRequest",
    "TokenResponse",
    "UserCreate",
    "UserResponse",
    "WalletLoginRequest",
    "WalletLoginResponse",
    "WalletNonceRequest",
    "WalletNonceResponse",
]
