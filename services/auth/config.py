"""
Configuration of the authentication service

The settings only services/auth reads: token signing, the sign-in methods, the MCP endpoint
and its OAuth authorization server, cookies and TOTP. The shared ones (database, Redis, token
verification, rate limiting, telemetry) are the kernel's: app.config.settings.
The variable names carry no prefix, the names this service has always used.
"""

from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class OAuthClientSettings(BaseModel):
    """One pre-registered OAuth client of the MCP endpoint (an entry of MCP_OAUTH_CLIENTS)."""

    client_id: str  # what the client calls itself: a name, or the URL of its metadata document
    name: str  # shown to the user on the consent page
    redirect_uris: list[str]  # the only places an authorization may be sent back to


class Settings(BaseSettings):
    """Settings of the authentication service."""

    # ============ Token signing ============
    # services/auth is the one issuer: it signs with an Ed25519 private key (EdDSA) and serves the
    # public key at /.well-known/jwks.json. Issuer and verification keys are kernel settings
    # (JWT_ISSUER, JWT_PUBLIC_KEYS, JWT_TRUSTED_PUBLIC_KEYS).
    # Signing key: PKCS#8 PEM, or its base64 body on one line. Required in production
    # (this or JWT_PRIVATE_KEY_FILE); generate one with `make jwt-key`.
    JWT_PRIVATE_KEY: str | None = None
    # File holding the signing key; JWT_PRIVATE_KEY wins. Outside production a missing
    # file is created on first start (default: jwt.dev.pem in the working directory).
    JWT_PRIVATE_KEY_FILE: str | None = None
    # Access token expiration (minutes). Keep it short: logout and revocation end the session in
    # Redis, which only the services of this deployment check. A service that verifies with the
    # public key alone cannot see them, so it accepts a revoked access token until the token expires.
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    # Refresh token expiration (days); also how long a session lives without being refreshed.
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7

    # ============ Wallet sign-in (EIP-4361) ============
    # The Sign-In with Ethereum message a wallet shows its user and signs to log in. The values
    # are checked when the settings load, so one that would render a malformed message stops the startup.
    # host[:port] of the site asking for the signature; wallets warn when the page differs.
    SIWE_DOMAIN: str = Field(default="localhost:5173", min_length=1)
    SIWE_URI: str = Field(default="http://localhost:5173", min_length=1)  # That site's origin
    SIWE_STATEMENT: str = "Sign in to Dexter."  # One line telling the user what they sign; may be empty
    SIWE_CHAIN_ID: int = Field(default=1, gt=0)  # EIP-155 chain ID shown to the user; the signature ignores it
    # How long an issued message may be signed and returned (seconds); each one works once.
    SIWE_NONCE_TTL_SECONDS: int = Field(default=300, gt=0)

    # ============ Passkeys (WebAuthn) ============
    # Signing in with a device credential, as an additional way into an existing account.
    # The values are checked when the settings load, so a malformed one stops the startup.
    # The domain passkeys are bound to: a bare domain, no scheme or port. Changing it later orphans every passkey.
    PASSKEY_RP_ID: str = Field(default="localhost", min_length=1)
    PASSKEY_RP_NAME: str = Field(default="Dexter", min_length=1)  # Shown by the browser when a passkey is created
    PASSKEY_ORIGINS: list[str] = Field(default=["http://localhost:5173"], min_length=1)  # Pages allowed to use passkeys
    PASSKEY_CHALLENGE_TTL_SECONDS: int = Field(default=300, gt=0)  # How long the user has to complete a ceremony

    # ============ Rate limiting ============
    # Password login, wallet nonce / login, token refresh: the endpoints open to guessing and flooding,
    # limited on top of the general rule of every route (RATE_LIMIT_API_*, a kernel setting).
    RATE_LIMIT_AUTH_REQUESTS: int = Field(default=20, ge=0)  # 0 = no limit
    RATE_LIMIT_AUTH_WINDOW_SECONDS: int = Field(default=60, gt=0)

    # ============ MCP ============
    # Model Context Protocol endpoint (POST /mcp): lets AI agents call the service's tools.
    # Callers authenticate with an API key (X-Api-Key / X-Api-Secret), or with a token a user
    # granted them through the OAuth authorization server below.
    MCP_ENABLED: bool = True
    # OAuth 2.1 authorization of the MCP endpoint: this service is its own authorization server
    # for public clients (authorization code + PKCE). Off, the OAuth endpoints do not exist and
    # /mcp takes API keys only. The values are checked at startup (services.auth.services.oauth.load_oauth_config).
    MCP_OAUTH_ENABLED: bool = True
    # Public base URL of this API: a bare origin, no path and no trailing slash. https in production.
    MCP_OAUTH_ISSUER: str = "http://localhost:8000"
    # The frontend page that signs a user in; a browser without a session is sent there.
    MCP_OAUTH_LOGIN_URL: str = "http://localhost:5173/login"
    # Pre-registered clients, as a JSON list of {"client_id", "name", "redirect_uris"}. A listed
    # client always wins over fetching, also when its client_id is a metadata document URL.
    MCP_OAUTH_CLIENTS: list[OAuthClientSettings] = []
    # Accept clients that identify themselves with a Client ID Metadata Document (an https URL).
    MCP_OAUTH_CLIENT_METADATA_DOCUMENTS: bool = True

    # ============ Cookie ============
    COOKIE_SECURE: bool = False  # False in development, True in production
    COOKIE_DOMAIN: str | None = None  # If set, cookies are only valid for this domain

    # ============ TOTP ============
    TOTP_ISSUER: str = "dexter"  # TOTP issuer name
    TOTP_ENCRYPTION_SALT: str = "totp_encryption_salt_v1"  # Salt for TOTP encryption

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", case_sensitive=True, extra="ignore")

    @field_validator("PASSKEY_RP_ID")
    @classmethod
    def _rp_id_is_a_bare_domain(cls, value: str) -> str:
        if "://" in value or ":" in value or "/" in value:
            raise ValueError("must be a bare domain, without scheme, port or path")
        return value

    @field_validator("SIWE_STATEMENT")
    @classmethod
    def _statement_is_a_single_line(cls, value: str) -> str:
        # EIP-4361 gives the statement one line; a line break would shift every field after it.
        if "\n" in value or "\r" in value:
            raise ValueError("must be a single line")
        return value


settings = Settings()
