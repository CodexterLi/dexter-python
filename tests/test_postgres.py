"""The connection URL of the database: what is read from DATABASE_URL, and what a malformed one reveals."""

import traceback
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

import pytest
from sqlalchemy import make_url

from app.config.settings import settings
from app.db import postgres


@pytest.mark.parametrize("scheme", ["postgres", "postgresql", "postgresql+asyncpg"])
@pytest.mark.parametrize(
    "password",
    [
        # Providers hand out URLs with passwords like these, not always escaped.
        *(pytest.param(f"47{special}zq", id=f"unescaped-{special}") for special in "/#?:[+% "),
        *(pytest.param(quote(f"47{special}zq", safe=""), id=f"escaped-{special}") for special in "/#?:[+% @"),
    ],
)
def test_the_password_in_the_url_reaches_the_server(
    monkeypatch: pytest.MonkeyPatch, scheme: str, password: str
) -> None:
    monkeypatch.setattr(settings, "DATABASE_URL", f"{scheme}://app:{password}@db.internal:6432/shop?sslmode=require")

    url = make_url(postgres.get_database_url())

    assert url.password == make_url(f"x://:{password}@").password
    assert (url.drivername, url.username, url.host, url.port, url.database, dict(url.query)) == (
        "postgresql+asyncpg",
        "app",
        "db.internal",
        6432,
        "shop",
        {},
    )
    assert postgres.get_connect_args()["ssl"] is True
    assert make_url(postgres.get_psycopg_conninfo()) == url.set(drivername="postgresql", query={"sslmode": "require"})


@pytest.mark.parametrize(
    "url",
    [
        pytest.param("postgres://app:4711@zq9x@db.internal/shop", id="at"),
        pytest.param("postgres://app:4711@db:zq9x@db.internal:5432/shop", id="at-and-colon"),
        pytest.param("postgres://app:4711@db/zq9x@db.internal:5432/shop", id="at-and-slash"),
        pytest.param("postgres://app:4711@db?zq9x@db.internal:5432/shop", id="at-and-question-mark"),
        pytest.param("postgres://app@db.internal:zq9x/shop", id="port"),
        pytest.param("app:4711zq9x@db.internal/shop", id="no-scheme"),
    ],
)
@pytest.mark.parametrize("read", [postgres.get_database_url, postgres.get_psycopg_conninfo, postgres.get_connect_args])
def test_a_malformed_url_is_refused_without_quoting_it(
    monkeypatch: pytest.MonkeyPatch, url: str, read: Callable[[], Any]
) -> None:
    monkeypatch.setattr(settings, "DATABASE_URL", url)

    with pytest.raises(ValueError, match="DATABASE_URL is malformed") as refused:
        read()

    shown = "".join(traceback.format_exception(refused.value))
    assert not any(part in shown for part in ("4711", "zq9x", "db.internal"))
