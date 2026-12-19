"""Alembic environment: migrations run against the database the services are configured for.

The services share one database and one Alembic setup. Each service's revisions are a
branch of their own, labelled with its name, in services/<name>/migrations/versions,
and its tables are the ones on the metadata of its models (services/<name>/models
exports Base). `-x service=<name>` (`make migration SERVICE=<name>`) compares the
database with that service's models only; without it, autogenerate and `alembic check`
compare it with every service's.

The URL and the connection arguments come from app.config.settings (the .env), never
from a file of Alembic's own. A caller that already holds a connection, such as the
database tests, passes it in `config.attributes["connection"]` and the migrations run
on it.
"""

from __future__ import annotations

import asyncio
import importlib
import logging
from pathlib import Path
from typing import TYPE_CHECKING, cast

from alembic import context
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.db.postgres import get_connect_args, get_database_url

if TYPE_CHECKING:
    from alembic.runtime.environment import NameFilterParentNames, NameFilterType
    from sqlalchemy import MetaData
    from sqlalchemy.engine import Connection

config = context.config

# Alembic's progress ("Running upgrade ...") on the command line; a caller that set
# up logging of its own, such as pytest, keeps it.
if not logging.getLogger().handlers:
    logging.basicConfig(format="%(levelname)-5.5s [%(name)s] %(message)s", level=logging.WARNING)
    logging.getLogger("alembic").setLevel(logging.INFO)

SERVICES_DIR = Path(__file__).resolve().parent.parent / "services"

# Procrastinate's tables come from its own revisions (the "procrastinate" branch),
# not from the models: autogenerate must not offer to drop them.
PROCRASTINATE_PREFIX = "procrastinate_"


def service_metadata() -> dict[str, MetaData]:
    """The metadata of every service that has models, by service name."""
    found = {}
    for models in sorted(SERVICES_DIR.glob("*/models/__init__.py")):
        name = models.parent.parent.name
        # The module is chosen by name at run time, so its Base is untyped here.
        base = importlib.import_module(f"services.{name}.models").Base
        found[name] = cast("MetaData", base.metadata)
    return found


metadata = service_metadata()
service = context.get_x_argument(as_dictionary=True).get("service")
if service is not None and service not in metadata:
    raise SystemExit(f"Unknown service {service!r}: services/<name>/models exports Base; known: {sorted(metadata)}")
target_metadata: MetaData | list[MetaData] = metadata[service] if service else list(metadata.values())
# The service's tables: those of its models, and any whose name carries its prefix (a
# table dropped from the models is still the service's, and its removal is detected).
owned_tables = set(metadata[service].tables) if service else set()


def include_name(name: str | None, type_: NameFilterType, parent_names: NameFilterParentNames) -> bool:
    """Leave out of autogenerate the tables no model describes on purpose, and other services' tables."""
    if type_ != "table":
        return True
    name = name or ""
    if name.startswith(PROCRASTINATE_PREFIX):
        return False
    return service is None or name in owned_tables or name.startswith(f"{service}_")


def run_migrations_offline() -> None:
    """Print the SQL instead of running it (`alembic upgrade heads --sql`)."""
    context.configure(
        url=get_database_url(),
        target_metadata=target_metadata,
        include_name=include_name,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata, include_name=include_name)
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    engine = create_async_engine(get_database_url(), connect_args=get_connect_args(), poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(do_run_migrations)
    finally:
        await engine.dispose()


def run_migrations_online() -> None:
    connection = config.attributes.get("connection")
    if connection is None:
        asyncio.run(run_async_migrations())
    else:
        do_run_migrations(connection)


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
