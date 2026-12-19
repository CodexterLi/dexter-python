"""
Configuration of the shared kernel

The settings every service reads: environment, secrets that protect stored data, token
verification, rate limiting, telemetry, Redis, PostgreSQL, CORS and the worker roles.
A service keeps the settings only it reads in its own package (services/<name>/config.py).
All settings are loaded from environment variables, with .env file support.
"""

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# The default SECRET_KEY: lets development run without setup, and is refused in production.
SECRET_KEY_PLACEHOLDER = "your-super-secret-key-change-in-production"
SECRET_KEY_MIN_LENGTH = 32


class Settings(BaseSettings):
    """Settings of the shared kernel."""

    # ============ Environment ============
    ENVIRONMENT: str = "development"  # production, development, test

    # ============ Security ============
    # Encrypts sensitive data at rest (TOTP secrets, stored credentials). Production refuses to
    # start on the placeholder or on fewer than SECRET_KEY_MIN_LENGTH characters (require_secret_key).
    SECRET_KEY: str = SECRET_KEY_PLACEHOLDER

    # ============ Token verification ============
    # Tokens are signed with an Ed25519 key (EdDSA) by services/auth alone; every service
    # verifies them with public keys (app.core.security.jwt).
    JWT_ISSUER: str = "dexter-python"  # "iss" claim; verifiers accept only this issuer
    # Public keys of services/auth: its current key and, after a rotation, the ones it signed with
    # before, until the refresh token lifetime has passed. Tokens under them must name a live login
    # session. services/auth adds the key it signs with itself, so its own list holds only the old
    # ones. Outside production an empty list falls back to the development key services/auth creates.
    # Its former name, JWT_PREVIOUS_PUBLIC_KEYS, is still read, so a rotation in progress survives the rename.
    JWT_PUBLIC_KEYS: list[str] = Field(
        default_factory=list, validation_alias=AliasChoices("JWT_PUBLIC_KEYS", "JWT_PREVIOUS_PUBLIC_KEYS")
    )
    # Public keys of other issuers (another backend that signs tokens). Their tokens have no
    # session here and are accepted on the signature alone.
    JWT_TRUSTED_PUBLIC_KEYS: list[str] = []

    # ============ Rate limiting ============
    # Requests allowed per client IP in each window, counted in Redis so every worker shares the count.
    # The client IP is the peer address the server reports: behind a reverse proxy the server must be
    # told to trust it (uvicorn --proxy-headers --forwarded-allow-ips, or FORWARDED_ALLOW_IPS),
    # otherwise every client shares the proxy's address and its one counter.
    RATE_LIMIT_ENABLED: bool = True
    # How long a request waits for the limiter (ms). A Redis that hangs instead of refusing would
    # otherwise hold every request for the socket timeout; past this the request is let through.
    RATE_LIMIT_TIMEOUT_MS: int = Field(default=200, gt=0)
    # Every route under /api/v1, of every service.
    RATE_LIMIT_API_REQUESTS: int = Field(default=600, ge=0)  # 0 = no limit
    RATE_LIMIT_API_WINDOW_SECONDS: int = Field(default=60, gt=0)

    # ============ Telemetry (OpenTelemetry) ============
    # Traces and metrics, sent to a collector over OTLP/HTTP. Requests get a trace ID for their
    # logs either way; this only decides whether anything is exported. Enabled without a
    # well-formed endpoint, the process refuses to start.
    TELEMETRY_ENABLED: bool = False
    TELEMETRY_ENDPOINT: str = ""  # Base URL of the collector, e.g. http://localhost:4318
    TELEMETRY_SERVICE_NAME: str = "dexter-python"  # service.name the telemetry is reported under
    # Share of the traces that start here which are recorded; a caller's sampling decision is followed.
    TELEMETRY_SAMPLE_RATIO: float = Field(default=1.0, ge=0.0, le=1.0)

    # ============ Redis ============
    REDIS_HOST: str = "localhost"
    REDIS_PORT: int = 6379
    REDIS_DB: int = 0
    REDIS_PASSWORD: str | None = None
    REDIS_USERNAME: str | None = None
    REDIS_URL: str | None = None
    REDIS_USE_SSL: bool = False
    REDIS_TIMEOUT: int = 10
    REDIS_POOL_MIN_SIZE: int = 5  # Minimum pool connections
    REDIS_POOL_MAX_SIZE: int = 20  # Maximum pool connections

    # ============ Database ============
    DATABASE_URL: str | None = None
    DB_USER: str | None = None
    DB_PASSWORD: str | None = None
    DB_HOST: str | None = None
    DB_PORT: int | None = None
    DB_NAME: str | None = None
    DB_SSL: bool = False
    DB_ECHO: bool = False  # Whether to log SQL statements

    # ============ Logging ============
    LOG_LEVEL: str = "INFO"

    # ============ CORS ============
    CORS_ORIGINS: list[str] = ["*"]

    # ============ Worker ============
    WORKER_INSTANCE_ID: str | None = None
    WORKER_SHUTDOWN_TIMEOUT_SECONDS: int = 30

    # ============ Scheduler ============
    SCHEDULER_ENABLED: bool = False

    # ============ Queue Worker ============
    QUEUE_WORKER_ENABLED: bool = False
    QUEUE_WORKER_CONSUMERS: list[str] = []

    # Pydantic v2 uses model_config instead of the Config class
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", case_sensitive=True, extra="ignore")


def require_secret_key(config: Settings) -> None:
    """Refuse a production configuration whose SECRET_KEY is the placeholder or too short.

    Data encrypted with a known or guessable key is not protected, so a deployment
    must not come up on one. Other environments keep the placeholder working.

    Raises:
        ValueError: in production, the key is the placeholder or shorter than SECRET_KEY_MIN_LENGTH.
    """
    if config.ENVIRONMENT != "production":
        return
    if config.SECRET_KEY == SECRET_KEY_PLACEHOLDER or len(config.SECRET_KEY) < SECRET_KEY_MIN_LENGTH:
        raise ValueError(
            f"SECRET_KEY must be a random value of at least {SECRET_KEY_MIN_LENGTH} characters in production "
            "(generate one with: openssl rand -hex 32)"
        )


# Global settings instance
settings = Settings()
