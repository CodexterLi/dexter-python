"""
Tests for what the log sinks must never contain: the values the code was working on
when it failed. Each test logs through the sinks setup_logging() installs and reads
back both of them, stdout and the log file.
"""

import io
import logging
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, Self

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.api.dependencies import DBSessionDep
from app.config.settings import settings
from app.core import logging as app_logging
from app.core.exceptions import register_exception_handlers
from app.core.logging import logger, setup_logging
from app.db import postgres

CANARY = "canary-secret-value"


@pytest.fixture
def read_logs(tmp_path: Path) -> Iterator[Callable[[], dict[str, str]]]:
    """Install the application's sinks on a buffer and a temporary file; call it to read both."""
    stdout = io.StringIO()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sys, "stdout", stdout)
        patch.setattr(app_logging, "LOG_PATH", tmp_path)
        setup_logging()
        yield lambda: {"stdout": stdout.getvalue(), "app.log": (tmp_path / "app.log").read_text(encoding="utf-8")}
    # The sinks above write to a buffer and a directory that are gone: put the usual ones back.
    setup_logging()


def _check_secret(api_secret: str) -> float:
    return len(api_secret) / 0


def _log_with_loguru() -> None:
    logger.exception("Check failed")


def _log_with_standard_logging() -> None:
    logging.getLogger("some.library").exception("Check failed")


@pytest.mark.parametrize("log_exception", [_log_with_loguru, _log_with_standard_logging])
def test_traceback_leaves_out_the_values_of_variables(
    read_logs: Callable[[], dict[str, str]], log_exception: Callable[[], None]
) -> None:
    try:
        _check_secret(CANARY)
    except ZeroDivisionError:
        log_exception()

    for sink, text in read_logs().items():
        assert "_check_secret" in text, f"{sink} has no traceback"
        assert "ZeroDivisionError" in text, f"{sink} has no traceback"
        assert CANARY not in text, f"{sink} shows the value of a local variable"


class _Session:
    """Stands in for a database session no statement is run on."""

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None: ...

    async def commit(self) -> None: ...

    async def rollback(self) -> None: ...

    async def close(self) -> None: ...


class _Credentials(BaseModel):
    username: str
    password: str


async def _accept(credentials: _Credentials, db: DBSessionDep) -> None: ...


async def _fail_validation(db: DBSessionDep) -> None:
    _Credentials.model_validate({"password": CANARY})


async def _refuse(db: DBSessionDep) -> None:
    raise HTTPException(status_code=401, detail="Invalid API key")


@pytest.mark.parametrize(
    ("endpoint", "status", "logged"),
    [
        pytest.param(_accept, 400, "RequestValidationError: body.username: Field required", id="request-body"),
        pytest.param(_fail_validation, 400, "_Credentials is invalid: username: Field required", id="model"),
        # Nothing but this line records why a request was refused.
        pytest.param(_refuse, 401, "401: Invalid API key", id="refusal"),
    ],
)
def test_failed_request_is_logged_with_its_reason_but_no_values(
    read_logs: Callable[[], dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
    endpoint: Callable[..., Any],
    status: int,
    logged: str,
) -> None:
    monkeypatch.setattr(postgres, "get_session_factory", lambda: _Session)
    app = FastAPI()
    register_exception_handlers(app)
    app.post("/login")(endpoint)

    response = TestClient(app).post("/login", json={"password": CANARY})

    assert response.status_code == status
    for sink, text in read_logs().items():
        assert CANARY not in text, f"{sink} shows a submitted value"
        assert f"Database session error: {logged}" in text


def test_database_errors_leave_out_bound_values(monkeypatch: pytest.MonkeyPatch) -> None:
    # SQLAlchemy otherwise ends the message of a failed statement with its parameters.
    monkeypatch.setattr(settings, "DATABASE_URL", "postgresql://user:password@localhost/unused")
    monkeypatch.setattr(postgres, "_engine", None)

    assert postgres.get_engine().sync_engine.hide_parameters
