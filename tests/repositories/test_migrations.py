"""The migrations against a real PostgreSQL (see conftest.py).

The models and the migrations describe the same schema twice: a model column the
migrations lack only shows up as a failing query in production, and a change to a
model without a revision only shows up at the next deploy.
"""

from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from .conftest import run_alembic

SERVICES_WITH_MODELS = sorted(path.parent.parent.name for path in Path("services").glob("*/models/__init__.py"))


@pytest.mark.asyncio
async def test_the_models_are_what_the_migrations_build(db_engine: AsyncEngine) -> None:
    # `alembic check` fails on any difference autogenerate would write a revision for.
    await run_alembic(db_engine, command.check)


@pytest.mark.parametrize("service", SERVICES_WITH_MODELS)
@pytest.mark.asyncio
async def test_each_service_models_are_what_its_migrations_build(db_engine: AsyncEngine, service: str) -> None:
    # `make migration SERVICE=<name>` compares the database with that service's models
    # only: other services' tables must not show up as tables to drop.
    await run_alembic(db_engine, command.check, service)


@pytest.mark.asyncio
async def test_the_project_migrations_go_down_and_up_again(db_engine: AsyncEngine) -> None:
    # Procrastinate's own revisions are irreversible; the auth service's branch is not.
    await run_alembic(db_engine, lambda config: command.downgrade(config, "auth@base"))
    async with db_engine.connect() as connection:
        tables = await connection.scalars(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'"))
        assert not {"users", "passkeys", "api_keys"} & set(tables)

    await run_alembic(db_engine, lambda config: command.upgrade(config, "heads"))
    await run_alembic(db_engine, command.check)


@pytest.mark.asyncio
async def test_procrastinate_tables_are_migrated_too(db_engine: AsyncEngine) -> None:
    async with db_engine.connect() as connection:
        tables = set(await connection.scalars(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")))

    assert {"procrastinate_jobs", "procrastinate_periodic_defers"} <= tables
