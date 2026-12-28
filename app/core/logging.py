"""
Unified logging configuration module. Bridges the standard logging module with loguru
so logs display correctly regardless of which logging library is used.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger

from app.config.settings import settings
from app.core.tracing import get_span_id, get_trace_id

if TYPE_CHECKING:
    from types import FrameType

    from loguru import Record

LOG_PATH = Path("logs")
LOG_PATH.mkdir(exist_ok=True)

# {extra[request_id]} is the ID of the HTTP request being handled (see app.core.request_id);
# {extra[trace_id]} and {extra[span_id]} name the trace and the span the record was written in
# (see app.core.tracing). Each is "-" where it does not apply.
LOG_FORMAT = "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | <level>{level: <8}</level> | {extra[request_id]} | {extra[trace_id]} | {extra[span_id]} | <cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - <level>{message}</level>"


def add_trace_context(record: Record) -> None:
    """Stamp a log record with the IDs of the span it is written in.

    Read at the moment of logging, so a record written inside a child span (a
    job run, a tool call) names that span. Outside any span the fields keep
    what the caller bound, or the "-" default.
    """
    trace_id = get_trace_id()
    if trace_id:
        record["extra"]["trace_id"] = trace_id
        record["extra"]["span_id"] = get_span_id()


class InterceptHandler(logging.Handler):
    """Redirect standard logging records to loguru."""

    def emit(self, record: logging.LogRecord) -> None:
        level: str | int
        try:
            level = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno

        frame: FrameType | None = logging.currentframe()
        depth = 2
        while frame is not None and frame.f_code.co_filename == logging.__file__:
            frame = frame.f_back
            depth += 1

        logger.opt(depth=depth, exception=record.exc_info).log(level, record.getMessage())


def setup_logging(debug: bool = False) -> None:
    """Configure loguru and redirect standard logging output to it."""
    logger.remove()

    # Defaults for records written outside a request or a span; the request ID
    # middleware and add_trace_context override them.
    logger.configure(extra={"request_id": "-", "trace_id": "-", "span_id": "-"}, patcher=add_trace_context)

    configured_level = settings.LOG_LEVEL.upper()
    level = "DEBUG" if debug or configured_level == "DEBUG" else configured_level

    # diagnose=False: loguru would otherwise write the value of every variable a traceback
    # passes through, and with it the secrets the failing code was working on.
    logger.add(sys.stdout, format=LOG_FORMAT, level=level, colorize=True, diagnose=False)

    logger.add(
        LOG_PATH / "app.log",
        rotation="10 MB",
        retention="1 week",
        format=LOG_FORMAT,
        level="DEBUG",
        compression="zip",
        diagnose=False,
    )

    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    logging.getLogger("sqlalchemy.pool").setLevel(logging.WARNING)
    logging.getLogger("sqlalchemy.dialects").setLevel(logging.WARNING)
    logging.getLogger("sqlalchemy.orm").setLevel(logging.WARNING)

    logging.basicConfig(handlers=[InterceptHandler()], level=0, force=True)

    for logger_name in logging.root.manager.loggerDict:
        if not logger_name.startswith("sqlalchemy"):
            logging.getLogger(logger_name).handlers = []
            logging.getLogger(logger_name).propagate = True
            logging.getLogger(logger_name).setLevel(logging.INFO)

    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    logging.getLogger("uvicorn.error").setLevel(logging.WARNING)

    # HTTPX2 request logs include the full URL, including query parameters.
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    logging.getLogger("httpcore2").setLevel(logging.WARNING)

    logger.info(f"Logging system initialized, level: {level}")


__all__ = ["logger", "setup_logging"]
