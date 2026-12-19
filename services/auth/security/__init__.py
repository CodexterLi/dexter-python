"""
Security of the authentication service

Token signing, password hashing, cookie management, TOTP two-factor
authentication, wallet verification, and API key utilities. Verifying tokens is
the kernel's (app.core.security.jwt), shared with every service.
"""

from app.core.security.jwt import (
    JWKS_PATH,
    TOKEN_TYPE_ACCESS,
    TOKEN_TYPE_MCP_ACCESS,
    TOKEN_TYPE_MCP_REFRESH,
    TOKEN_TYPE_REFRESH,
    TokenClaims,
    TokenData,
)
from app.http.auth import ACCESS_TOKEN_COOKIE_NAME, REFRESH_TOKEN_COOKIE_NAME
from services.auth.security.apikey import (
    generate_api_key,
    generate_api_secret,
    hash_secret,
    verify_secret,
)
from services.auth.security.cookie import (
    clear_auth_cookies,
    set_access_token_cookie,
    set_refresh_token_cookie,
)
from services.auth.security.password import get_password_hash, verify_password
from services.auth.security.tokens import (
    create_access_token,
    create_refresh_token,
    decode_token,
    get_token_keys,
    issue_token,
    verify_token,
)
from services.auth.security.totp import (
    decrypt_totp_secret,
    encrypt_totp_secret,
    generate_totp_secret,
    get_totp_uri,
    verify_totp,
)
from services.auth.security.wallet import (
    SignInMessage,
    checksum_address,
    generate_nonce,
    sign_in_nonce,
    verify_wallet_signature,
)

__all__ = [
    "ACCESS_TOKEN_COOKIE_NAME",
    "JWKS_PATH",
    "REFRESH_TOKEN_COOKIE_NAME",
    "TOKEN_TYPE_ACCESS",
    "TOKEN_TYPE_MCP_ACCESS",
    "TOKEN_TYPE_MCP_REFRESH",
    "TOKEN_TYPE_REFRESH",
    "SignInMessage",
    "TokenClaims",
    "TokenData",
    "checksum_address",
    "clear_auth_cookies",
    "create_access_token",
    "create_refresh_token",
    "decode_token",
    "decrypt_totp_secret",
    "encrypt_totp_secret",
    "generate_api_key",
    "generate_api_secret",
    "generate_nonce",
    "generate_totp_secret",
    "get_password_hash",
    "get_token_keys",
    "get_totp_uri",
    "hash_secret",
    "issue_token",
    "set_access_token_cookie",
    "set_refresh_token_cookie",
    "sign_in_nonce",
    "verify_password",
    "verify_secret",
    "verify_token",
    "verify_totp",
    "verify_wallet_signature",
]
