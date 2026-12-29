"""
Trace context (W3C Trace Context, https://www.w3.org/TR/trace-context/)

A trace ID stays the same in every service a business flow passes through; a
span ID names one operation inside it. Both are OpenTelemetry's: this module
never parses or builds a traceparent value itself.

- Inbound: FastAPI's native telemetry (configured by http_telemetry) opens one
  server span per HTTP request. It joins the trace named by a well-formed
  traceparent header and starts a new one otherwise. TraceContextMiddleware
  covers the requests it leaves out, so every request has a trace ID.
- In the request: get_trace_id() returns the ID, and every log record written
  while a span is active carries `trace_id` and `span_id` fields.
- Outbound: send get_traceparent() under TRACE_HEADER (an HTTP header or a
  message field) so the next service joins the same trace.
- Background work: start_span() opens the span of a job run or a consumed
  message; untraced() keeps probes and polling loops out of the traces.

Whether spans are exported, and where to, is decided in app.core.telemetry.
The header name and format are shared with the Go backends (docs/api/contract.yaml).
"""

import traceback
from collections.abc import Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from typing import Any

from fastapi.telemetry import TelemetryConfig
from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.metrics import MeterProvider
from opentelemetry.sdk.trace.id_generator import RandomIdGenerator
from opentelemetry.trace import (
    NonRecordingSpan,
    Span,
    SpanContext,
    SpanKind,
    Status,
    StatusCode,
    TraceFlags,
    TracerProvider,
    format_span_id,
    format_trace_id,
)
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from starlette.types import ASGIApp, Receive, Scope, Send

TRACE_HEADER = "traceparent"

# Requests that are answered without a span: load balancers and container health
# checks probe them every few seconds, which would drown the real traffic.
UNTRACED_PATHS = frozenset({"/health"})

# The name spans opened by this application are reported under.
TRACER_NAME = "dexter"

_PROPAGATOR = TraceContextTextMapPropagator()
_ID_GENERATOR = RandomIdGenerator()
# Resolves to the installed tracer provider on first use (app.core.telemetry).
_tracer = trace.get_tracer(TRACER_NAME)


def _is_untraced(scope: Mapping[str, Any]) -> bool:
    return scope.get("path") in UNTRACED_PATHS


def http_telemetry(
    *, tracer_provider: TracerProvider | None = None, meter_provider: MeterProvider | None = None
) -> TelemetryConfig:
    """Return how FastAPI records HTTP requests; pass it to `FastAPI(telemetry=...)`.

    One server span per request, named by method and route template, and the
    request duration histogram. The providers default to OpenTelemetry's global
    ones, which app.core.telemetry installs at startup; tests pass their own.

    Switched off on purpose: the spans FastAPI can open around dependency
    resolution and serialization (one span per request is the unit here), its
    log records of unhandled exceptions (they carry the exception message; see
    record_exception), and exporters configured from OTEL_* variables behind
    the application's back (TELEMETRY_* is the one switch).
    """
    return {
        "tracer_provider": tracer_provider,
        "meter_provider": meter_provider,
        "operation_spans": False,
        "logs": False,
        "auto_configure": False,
        "exclude": _is_untraced,
    }


def get_trace_id() -> str:
    """Return the trace ID of the active span (32 lowercase hex characters), or "" when there is none."""
    span_context = trace.get_current_span().get_span_context()
    return format_trace_id(span_context.trace_id) if span_context.is_valid else ""


def get_span_id() -> str:
    """Return the ID of the active span (16 lowercase hex characters), or "" when there is none."""
    span_context = trace.get_current_span().get_span_context()
    return format_span_id(span_context.span_id) if span_context.is_valid else ""


def get_traceparent() -> str:
    """Return the traceparent value to send on outbound calls, or "" when no span is active."""
    carrier: dict[str, str] = {}
    _PROPAGATOR.inject(carrier)
    return carrier.get(TRACE_HEADER, "")


def start_span(
    name: str,
    *,
    kind: SpanKind = SpanKind.INTERNAL,
    attributes: Mapping[str, Any] | None = None,
    traceparent: str | None = None,
) -> AbstractContextManager[Span]:
    """Open a span and make it the active one for the `with` block.

    For work that is not an HTTP request: a job run, a consumed message, a call
    to another system. Pass the `traceparent` a producer sent along (a message
    field) to join its trace; a missing or malformed value starts a new trace.

    A failure is not recorded automatically: call record_exception, which
    leaves the exception message out.
    """
    parent = _PROPAGATOR.extract({TRACE_HEADER: traceparent}) if traceparent else None
    return _tracer.start_as_current_span(
        name,
        context=parent,
        kind=kind,
        attributes=dict(attributes) if attributes else None,
        record_exception=False,
        set_status_on_exception=False,
    )


def record_exception(span: Span, exc: BaseException) -> None:
    """Mark a span as failed by an exception: its type and where it was raised, never its message.

    An exception message routinely quotes what the code was working on (SQL
    parameters, a token, a URL with credentials), and spans leave the process.
    The complete error is in the log, under the same trace ID; for a queue message,
    which it may quote, only in the dead-letter queue once retries are used up.
    """
    error_type = _type_name(exc)
    span.add_event(
        "exception",
        {
            "exception.type": error_type,
            "exception.stacktrace": "".join(traceback.format_tb(exc.__traceback__)),
        },
    )
    span.set_attribute("error.type", error_type)
    span.set_status(Status(StatusCode.ERROR))


def _type_name(exc: BaseException) -> str:
    """Return the fully qualified class name of an exception, as FastAPI reports it in `error.type`."""
    cls = type(exc)
    return cls.__qualname__ if cls.__module__ == "builtins" else f"{cls.__module__}.{cls.__qualname__}"


def _unrecorded_span() -> Span:
    """Return a span that names a new trace and is never recorded or exported."""
    return NonRecordingSpan(
        SpanContext(
            trace_id=_ID_GENERATOR.generate_trace_id(),
            span_id=_ID_GENERATOR.generate_span_id(),
            is_remote=False,
            trace_flags=TraceFlags(TraceFlags.DEFAULT),
        )
    )


@contextmanager
def untraced() -> Iterator[None]:
    """Run a block whose spans are dropped: a health probe, a polling loop.

    The block still gets a trace ID for its log records. It works by making an
    unsampled span the active one: the sampler drops the children of an
    unsampled parent, so the SQL and Redis spans of the block are never recorded.
    """
    with trace.use_span(_unrecorded_span(), end_on_exit=False):
        yield


class TraceContextMiddleware:
    """ASGI middleware that makes sure every HTTP request runs inside a trace.

    FastAPI has already opened the server span when this runs. Two things are
    left to do here. A request FastAPI did not open a span for (an untraced
    path, or no tracer provider installed) gets an unrecorded one, so it has a
    trace ID all the same. And an exception no handler dealt with is recorded
    on the span on its way out.

    Register it right before RequestIDMiddleware so both wrap every other
    middleware. The handler for unexpected errors may run outside this
    middleware and reads the IDs from the request state instead.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        span = trace.get_current_span()
        token = None
        if not span.get_span_context().is_valid:
            span = _unrecorded_span()
            token = otel_context.attach(trace.set_span_in_context(span))

        # The scope outlives this middleware, so the 500 handler can still read the IDs.
        state = scope.setdefault("state", {})
        state["trace_id"] = format_trace_id(span.get_span_context().trace_id)
        state["span_id"] = format_span_id(span.get_span_context().span_id)

        try:
            await self.app(scope, receive, send)
        except Exception as exc:
            record_exception(span, exc)
            raise
        finally:
            if token is not None:
                otel_context.detach(token)
