"""
Security mechanisms shared by every service

Token verification (jwt), the key formats (token_keys), CSRF protection,
encryption of stored secrets and fetching of public URLs. Signing tokens,
passwords, TOTP, wallets and cookies are the authentication service's
(services/auth/security).
"""

from app.core.security.jwt import (
    JWKS_PATH,
    TOKEN_TYPE_ACCESS,
    TOKEN_TYPE_MCP_ACCESS,
    TOKEN_TYPE_MCP_REFRESH,
    TOKEN_TYPE_REFRESH,
    TokenClaims,
    TokenData,
    VerificationKeys,
    get_verification_keys,
    verify_token,
)

__all__ = [
    "JWKS_PATH",
    "TOKEN_TYPE_ACCESS",
    "TOKEN_TYPE_MCP_ACCESS",
    "TOKEN_TYPE_MCP_REFRESH",
    "TOKEN_TYPE_REFRESH",
    "TokenClaims",
    "TokenData",
    "VerificationKeys",
    "get_verification_keys",
    "verify_token",
]
