"""A real PostgreSQL database for the repository and migration tests.

Repositories are SQL: what they get wrong (a model that drifted from the
migrations, a constraint that is not there, a column that does not round-trip)
only shows against the real thing. Every test here gets an empty database of
its own with every migration applied (`alembic upgrade heads`), and never sees
another test's rows; the database is dropped when the test ends. The migrations
run once per session, into a template database each test's database is copied
from.

These tests need a server, so they are opt-in: without TEST_DATABASE_URL they
are skipped and `make test` needs no infrastructure. `make test-db` starts a
throwaway PostgreSQL, runs them and removes it.

This is the pattern for a new repository: take the `db` fixture, build the
repository on it, assert on what comes back. No mocks of the session.
"""

import argparse
import asyncio
import os
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from urllib.parse import unquote, urlsplit

import asyncpg
import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from sqlalchemy import URL, Connection
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from services.auth.models.user import User
from services.auth.repositories.user_repository import UserRepository

# The server tests may create databases on, as a connection URL of a role allowed to.
TEST_DATABASE_URL_ENV = "TEST_DATABASE_URL"

PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"


def _server_url() -> str:
    server_url = os.environ.get(TEST_DATABASE_URL_ENV)
    if not server_url:
        pytest.skip(f"{TEST_DATABASE_URL_ENV} is not set: this test needs PostgreSQL (run `make test-db`)")
    return server_url


def _engine_url(server_url: str, database: str) -> URL:
    """The SQLAlchemy URL of one database on the server TEST_DATABASE_URL names."""
    parts = urlsplit(server_url)
    return URL.create(
        "postgresql+asyncpg",
        username=unquote(parts.username or ""),
        password=unquote(parts.password or ""),
        host=parts.hostname,
        port=parts.port,
        database=database,
    )


def alembic_config(connection: Connection, service: str | None = None) -> Config:
    """The project's Alembic configuration, run on a connection the caller holds (see migrations/env.py).

    With a service, as `-x service=<name>` does on the command line, autogenerate and
    `alembic check` compare the database with that service's models only.
    """
    config = Config(toml_file=str(PYPROJECT))
    config.attributes["connection"] = connection
    if service is not None:
        config.cmd_opts = argparse.Namespace(x=[f"service={service}"])
    return config


async def run_alembic(engine: AsyncEngine, step: Callable[[Config], None], service: str | None = None) -> None:
    """Run an Alembic command on the database of an engine, and commit what it did."""
    async with engine.connect() as connection:
        await connection.run_sync(lambda sync_connection: step(alembic_config(sync_connection, service)))
        await connection.commit()


async def _create_migrated_template(server_url: str, name: str) -> None:
    admin = await asyncpg.connect(server_url)
    try:
        await admin.execute(f'CREATE DATABASE "{name}"')
    finally:
        await admin.close()
    engine = create_async_engine(_engine_url(server_url, name))
    try:
        await run_alembic(engine, lambda config: command.upgrade(config, "heads"))
    finally:
        # A template can only be copied while nobody is connected to it.
        await engine.dispose()


async def _drop_database(server_url: str, name: str) -> None:
    admin = await asyncpg.connect(server_url)
    try:
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    finally:
        await admin.close()


@pytest.fixture(scope="session")
def migrated_template() -> Iterator[str]:
    """The name of a database with every migration applied, built once per session."""
    server_url = _server_url()
    name = f"dexter_test_template_{uuid.uuid4().hex}"
    asyncio.run(_create_migrated_template(server_url, name))
    try:
        yield name
    finally:
        asyncio.run(_drop_database(server_url, name))


@pytest_asyncio.fixture
async def db_engine(migrated_template: str) -> AsyncIterator[AsyncEngine]:
    """An engine on a new database copied from the migrated template.

    Only databases this fixture created are ever touched: each has a random name.
    """
    server_url = _server_url()
    name = f"dexter_test_{uuid.uuid4().hex}"
    admin = await asyncpg.connect(server_url)
    await admin.execute(f'CREATE DATABASE "{name}" TEMPLATE "{migrated_template}"')
    engine = create_async_engine(_engine_url(server_url, name))
    try:
        yield engine
    finally:
        await engine.dispose()
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.close()


@pytest_asyncio.fixture
async def db(db_engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """A session on a fresh migrated database, configured as the application's own (app.db.postgres)."""
    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False, autoflush=False)
    async with factory() as session:
        yield session


def new_wallet_address() -> str:
    """A wallet address no other call returns, in the lower-case form users are stored under."""
    return "0x" + uuid.uuid4().hex + uuid.uuid4().hex[:8]


@pytest_asyncio.fixture
async def user(db: AsyncSession) -> User:
    """A stored wallet user."""
    return await UserRepository(db).create_wallet_user(new_wallet_address())
