"""
PostgreSQL database configuration module

Provides the async SQLAlchemy engine and session factory, including:
- Async engine configuration
- Connection pool management
- Session factory
- Health checks

The schema is not created here: Alembic owns it (migrations/, `make migrate`).
"""

import re
import urllib.parse
from collections.abc import AsyncGenerator
from typing import Any

from fastapi.exceptions import ValidationException
from pydantic import ValidationError
from sqlalchemy import URL, make_url, text
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.config.settings import settings
from app.core.exceptions import validation_message
from app.core.logging import logger

_engine: AsyncEngine | None = None
_async_session_factory: async_sessionmaker[AsyncSession] | None = None


def get_database_url() -> str:
    """Build the PostgreSQL connection URL; raises ValueError if the database config is incomplete or malformed."""
    if settings.DATABASE_URL:
        return _normalize_database_url(settings.DATABASE_URL)

    password = settings.DB_PASSWORD
    if not (settings.DB_USER and password and settings.DB_HOST and settings.DB_PORT and settings.DB_NAME):
        raise ValueError("Incomplete database config; check env vars: DB_USER, DB_PASSWORD, DB_HOST, DB_PORT, DB_NAME")

    # Not quote_plus(): nothing decodes its "+" for a space in this part of a URL.
    encoded_password = urllib.parse.quote(password, safe="")

    return (
        f"postgresql+asyncpg://{settings.DB_USER}:{encoded_password}"
        f"@{settings.DB_HOST}:{settings.DB_PORT}/{settings.DB_NAME}"
    )


def _parse_database_url(url: str) -> URL:
    """Parse DATABASE_URL; the error for a malformed one quotes nothing of it.

    Of the special characters a password may contain, only an unescaped "@" is ambiguous: it ends the
    credentials, and what follows would be taken for the host and shown in connection errors.
    """
    # A URL read from a file ends in a line break, which would become part of the database name or sslmode.
    scheme, separator, rest = re.sub(r"[\t\r\n]", "", url).strip().partition("://")
    credentials = re.match(r"[^:/]*(:[^@]*)?@", rest)  # where make_url() sees them
    try:
        if "@" in rest[credentials.end() if credentials else 0 :]:
            raise ValueError
        return make_url(f"{scheme.lower()}{separator}{rest}")
    except (ValueError, ArgumentError):
        raise ValueError(
            "DATABASE_URL is malformed: expected postgresql://user:password@host:port/name, "
            "with special characters percent-encoded (@ as %40)"
        ) from None


def _normalize_database_url(url: str) -> str:
    """Normalize external PostgreSQL URLs for SQLAlchemy asyncpg."""
    parsed = _parse_database_url(url)
    if parsed.drivername not in {"postgresql", "postgres", "postgresql+asyncpg"}:
        return url

    return parsed.set(drivername="postgresql+asyncpg", query={}).render_as_string(hide_password=False)


def _requires_ssl() -> bool:
    if settings.DB_SSL:
        return True
    if settings.DATABASE_URL:
        sslmode = _parse_database_url(settings.DATABASE_URL).normalized_query.get("sslmode", ("",))[0]
        # A fragment has no meaning here; it must not turn TLS off.
        return sslmode.partition("#")[0] in {"require", "verify-ca", "verify-full"}
    return bool(settings.DB_HOST and settings.DB_HOST.endswith(".neon.tech"))


def get_psycopg_conninfo() -> str:
    """Return the libpq connection string of the same database, for psycopg (Procrastinate)."""
    conninfo = make_url(get_database_url()).set(drivername="postgresql").render_as_string(hide_password=False)
    # SQLAlchemy leaves spaces as they are; libpq refuses them, with an error that quotes the password.
    conninfo = conninfo.replace(" ", "%20")
    return f"{conninfo}?sslmode=require" if _requires_ssl() else conninfo


def get_pool_config() -> dict[str, Any]:
    """Return the connection pool config for the current environment."""
    if settings.ENVIRONMENT == "production":
        return {
            "pool_size": 20,
            "max_overflow": 30,
            "pool_timeout": 30,
            "pool_recycle": 3600,
            "pool_pre_ping": True,
        }
    elif settings.ENVIRONMENT == "development":
        return {
            "pool_size": 5,
            "max_overflow": 10,
            "pool_timeout": 30,
            "pool_recycle": 1800,
            "pool_pre_ping": True,
        }
    else:  # test
        return {"poolclass": NullPool}


def get_connect_args() -> dict[str, Any]:
    """Return the asyncpg connection arguments: UTF-8, and TLS where the database requires it."""
    connect_args: dict[str, Any] = {"server_settings": {"client_encoding": "UTF8"}}
    if _requires_ssl():
        connect_args["ssl"] = True
    return connect_args


def get_engine() -> AsyncEngine:
    """Return the database engine (lazily initialized)."""
    global _engine
    if _engine is None:
        _engine = create_async_engine(
            get_database_url(),
            echo=settings.DB_ECHO,
            # Keep the parameters of a statement out of SQLAlchemy's error messages and of echoed SQL.
            hide_parameters=True,
            connect_args=get_connect_args(),
            **get_pool_config(),
        )
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """Return the session factory (lazily initialized)."""
    global _async_session_factory
    if _async_session_factory is None:
        _async_session_factory = async_sessionmaker(
            get_engine(),
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
            autocommit=False,
        )
    return _async_session_factory


def _failure_text(exc: Exception) -> str:
    """Describe a failure for the log.

    Whatever fails in a request passes through its session, validation errors
    included. Their own text quotes the submitted values, so they are described
    by what was validated and which fields failed.
    """
    if isinstance(exc, ValidationError):
        return f"{exc.title} is invalid: {validation_message(exc)}"
    if isinstance(exc, ValidationException):
        return f"{type(exc).__name__}: {validation_message(exc)}"
    return str(exc)


async def get_db() -> AsyncGenerator[AsyncSession]:
    """
    Dependency that provides a database session.

    Used with FastAPI Depends; ensures the session is properly closed when the request ends.
    """
    session_factory = get_session_factory()
    async with session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception as e:
            await session.rollback()
            logger.error(f"Database session error: {_failure_text(e)}")
            raise
        finally:
            await session.close()


async def close_db() -> None:
    """Close database connections."""
    global _engine, _async_session_factory
    if _engine is not None:
        await _engine.dispose()
        _engine = None
        _async_session_factory = None


async def check_db_health() -> bool:
    """Check whether the database connection is healthy."""
    try:
        engine = get_engine()
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        logger.debug("Database health check passed")
        return True
    except Exception as e:
        logger.error(f"Database health check failed: {e}")
        return False


__all__ = [
    "check_db_health",
    "close_db",
    "get_connect_args",
    "get_database_url",
    "get_db",
    "get_engine",
    "get_psycopg_conninfo",
    "get_session_factory",
]
