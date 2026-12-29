"""The connection URL of the database: what is read from DATABASE_URL, and what a malformed one reveals."""

import traceback
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

import pytest
from psycopg.conninfo import conninfo_to_dict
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
    assert conninfo_to_dict(postgres.get_psycopg_conninfo()) == {  # as libpq reads it
        "user": "app",
        "password": url.password,
        "host": "db.internal",
        "port": "6432",
        "dbname": "shop",
        "sslmode": "require",
    }


@pytest.mark.parametrize("password", ["s3 cret", "s3+cret", "s3%20cret", "p@ss/w:rd#?&=[é]"])
def test_the_password_setting_reaches_the_server_as_it_is(monkeypatch: pytest.MonkeyPatch, password: str) -> None:
    for name, value in {
        "DATABASE_URL": None,
        "DB_USER": "app",
        "DB_PASSWORD": password,
        "DB_HOST": "db.internal",
        "DB_PORT": 6432,
        "DB_NAME": "shop",
    }.items():
        monkeypatch.setattr(settings, name, value)

    assert make_url(postgres.get_database_url()).password == password
    assert conninfo_to_dict(postgres.get_psycopg_conninfo())["password"] == password


@pytest.mark.parametrize(
    "url",
    [
        pytest.param("postgresql://app:s3cret@db.internal/shop?sslmode=require\r\n", id="line-break-at-the-end"),
        pytest.param(" postgresql://app:s3cret@db.internal/shop?sslmode=require", id="space-at-the-start"),
        pytest.param("PostgreSQL://app:s3cret@db.internal/shop?sslmode=require", id="upper-case-scheme"),
        pytest.param("postgres://app:s3cret@db.internal/shop?sslmode=require#main", id="fragment"),
    ],
)
def test_the_url_is_read_as_written_by_hand_or_read_from_a_file(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    monkeypatch.setattr(settings, "DATABASE_URL", url)

    assert postgres.get_database_url() == "postgresql+asyncpg://app:s3cret@db.internal/shop"
    assert postgres.get_connect_args()["ssl"] is True


def test_the_user_name_may_contain_an_at_sign(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "DATABASE_URL", "postgresql://app@server:s3cret@db.internal/shop")

    url = make_url(postgres.get_database_url())

    assert (url.username, url.password, url.host) == ("app@server", "s3cret", "db.internal")


@pytest.mark.parametrize(
    "url",
    [
        pytest.param("postgres://app:4711@zq9x@db.internal/shop", id="at"),
        pytest.param("postgres://app:4711@db:zq9x@db.internal:5432/shop", id="at-and-colon"),
        pytest.param("postgres://app:4711@db/zq9x@db.internal:5432/shop", id="at-and-slash"),
        pytest.param("postgres://app:4711@db?zq9x@db.internal:5432/shop", id="at-and-question-mark"),
        pytest.param("postgres://app/4711:zq9x@db.internal/shop", id="slash-in-the-user-name"),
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
