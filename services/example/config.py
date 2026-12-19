"""
Example service settings.

Environment variables use the EXAMPLE_ prefix (e.g. EXAMPLE_GREETING), keeping each
service's configuration apart in a shared .env file. The shared settings (database,
Redis, token verification) are the kernel's: app.config.settings.
"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Example service settings."""

    GREETING: str = "Hello"  # How GET /api/v1/example/me greets the caller

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="EXAMPLE_",
        case_sensitive=True,
        extra="ignore",
    )


settings = Settings()
