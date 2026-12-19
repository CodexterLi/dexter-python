"""
OpenTelemetry setup

Builds the tracer and meter providers of a process (the API or the worker),
attaches the OTLP exporters when telemetry is enabled, records SQL statements
and Redis commands as child spans, and flushes what is buffered on shutdown.

A tracer provider is installed whether or not telemetry is enabled, so every
request has a valid trace ID for its logs; only the exporters depend on
TELEMETRY_ENABLED. Exporting happens on background threads: a collector that is
down or slow costs dropped telemetry, never a failed or slower request.

What leaves the process is deliberately narrow: no request or response bodies,
no headers, no query strings, no SQL parameters, no Redis keys or values, no
exception messages (see app.core.tracing.record_exception).
"""

import asyncio
import threading
from collections.abc import Callable, Iterable
from typing import Any
from urllib.parse import urlsplit

from loguru import logger
from opentelemetry import metrics, propagate, trace
from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.redis import RedisInstrumentor
from opentelemetry.instrumentation.system_metrics import SystemMetricsInstrumentor
from opentelemetry.metrics import CallbackOptions, Observation
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import SERVICE_NAME, Resource
from opentelemetry.sdk.trace import Span, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased
from opentelemetry.trace import SpanKind, Status, StatusCode, Tracer
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from redis.asyncio import Redis
from sqlalchemy import Engine, event
from sqlalchemy.engine import Connection, ExceptionContext, ExecutionContext
from sqlalchemy.pool import QueuePool

from app.config.settings import Settings
from app.core.tracing import TRACER_NAME

# Where an OTLP/HTTP collector takes each signal, relative to TELEMETRY_ENDPOINT.
TRACES_PATH = "/v1/traces"
METRICS_PATH = "/v1/metrics"

# How long one export request may take. It also bounds how long a flush can be
# held up by a collector that accepts the connection and never answers.
EXPORT_TIMEOUT_SECONDS = 5.0
# How long shutdown waits for the last spans and metrics to be sent.
SHUTDOWN_TIMEOUT_SECONDS = 5.0

QUERY_ATTRIBUTE = "url.query"
REDACTED = "REDACTED"

# Runtime metrics of this process. The host-wide ones the instrumentation also
# offers (disks, network, swap) describe the machine, not the service.
_PROCESS_METRICS: dict[str, list[str] | None] = {
    "process.cpu.time": ["user", "system"],
    "process.cpu.utilization": ["user", "system"],
    "process.memory.usage": None,
    "process.memory.virtual": None,
    "process.thread.count": None,
    "process.open_file_descriptor.count": None,
    "cpython.gc.collections": None,
}

# SQLAlchemy dialect name -> OpenTelemetry's name for the database system.
_DB_SYSTEMS = {"postgresql": "postgresql", "sqlite": "sqlite"}
_SPAN_ATTRIBUTE = "_telemetry_span"


def otlp_endpoint(config: Settings) -> str | None:
    """Return the collector's base URL without a trailing slash, or None when telemetry is disabled.

    Raises:
        ValueError: telemetry is enabled and TELEMETRY_ENDPOINT is empty or not
            an http(s) URL. The value is not echoed.
    """
    if not config.TELEMETRY_ENABLED:
        return None

    endpoint = config.TELEMETRY_ENDPOINT.strip()
    try:
        url = urlsplit(endpoint)
        well_formed = url.scheme in ("http", "https") and bool(url.hostname) and url.port != 0
    except ValueError:
        well_formed = False
    # Credentials belong in OTEL_EXPORTER_OTLP_HEADERS: a URL ends up in logs.
    if not well_formed or url.username is not None or url.query or url.fragment:
        raise ValueError(
            "TELEMETRY_ENDPOINT must be the http(s) base URL of an OTLP/HTTP collector, e.g. http://localhost:4318, "
            "when TELEMETRY_ENABLED is true"
        )
    return endpoint.rstrip("/")


class QueryRedactor(SpanProcessor):
    """Keeps query strings out of the exported spans.

    FastAPI records the query string of a request on its server span. A query
    string carries whatever a client puts in it: the `state` and PKCE challenge
    of an OAuth authorization request, a token of a careless integration. The
    path and the route template identify the request well enough.
    """

    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        if span.attributes and QUERY_ATTRIBUTE in span.attributes:
            span.set_attribute(QUERY_ATTRIBUTE, REDACTED)


class SqlTracer:
    """Opens a client span around every SQL statement an engine executes.

    The span carries the statement text as it is sent to the database, with
    its placeholders; the parameter values are never read. A failed statement
    is marked with the type of the driver error, not its message, which can
    quote the offending value.
    """

    def __init__(self, engine: Engine, tracer: Tracer) -> None:
        self._engine = engine
        self._tracer = tracer
        self._attributes: dict[str, Any] = {
            "db.system.name": _DB_SYSTEMS.get(engine.dialect.name, engine.dialect.name),
        }
        if engine.url.database:
            self._attributes["db.namespace"] = engine.url.database
        if engine.url.host:
            self._attributes["server.address"] = engine.url.host
        if engine.url.port:
            self._attributes["server.port"] = engine.url.port

        event.listen(engine, "before_cursor_execute", self._before_execute)
        event.listen(engine, "after_cursor_execute", self._after_execute)
        event.listen(engine, "handle_error", self._on_error)

    def remove(self) -> None:
        """Stop tracing the engine."""
        event.remove(self._engine, "before_cursor_execute", self._before_execute)
        event.remove(self._engine, "after_cursor_execute", self._after_execute)
        event.remove(self._engine, "handle_error", self._on_error)

    def _before_execute(
        self,
        conn: Connection,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: ExecutionContext | None,
        executemany: bool,
    ) -> None:
        if context is None:
            return
        # "SELECT", "INSERT", ...: low cardinality, as a span name has to be.
        words = statement.split(None, 1)
        operation = words[0].upper() if words else "SQL"
        span = self._tracer.start_span(
            operation,
            kind=SpanKind.CLIENT,
            attributes={**self._attributes, "db.operation.name": operation, "db.query.text": statement},
        )
        setattr(context, _SPAN_ATTRIBUTE, span)

    def _after_execute(
        self,
        conn: Connection,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: ExecutionContext | None,
        executemany: bool,
    ) -> None:
        span = getattr(context, _SPAN_ATTRIBUTE, None)
        if span is not None:
            span.end()

    def _on_error(self, context: ExceptionContext) -> None:
        span = getattr(context.execution_context, _SPAN_ATTRIBUTE, None)
        if span is None:
            return
        span.set_attribute("error.type", type(context.original_exception).__qualname__)
        span.set_status(Status(StatusCode.ERROR))
        span.end()


def _observe_pool(engine: Engine) -> Callable[[CallbackOptions], Iterable[Observation]]:
    """Build the callback that reports how many pooled connections are in use and idle."""
    name = f"{engine.url.host or ''}/{engine.url.database or ''}"

    def observe(_options: CallbackOptions) -> Iterable[Observation]:
        pool = engine.pool
        if not isinstance(pool, QueuePool):
            return
        for state, count in (("used", pool.checkedout()), ("idle", pool.checkedin())):
            yield Observation(count, {"db.client.connection.pool.name": name, "db.client.connection.state": state})

    return observe


class Telemetry:
    """The OpenTelemetry providers of this process and what is attached to them."""

    def __init__(self, config: Settings) -> None:
        """Build the providers; exporters are attached only when telemetry is enabled.

        Raises:
            ValueError: telemetry is enabled and TELEMETRY_ENDPOINT is empty or malformed.
        """
        endpoint = otlp_endpoint(config)
        self.enabled = endpoint is not None
        resource = Resource.create({SERVICE_NAME: config.TELEMETRY_SERVICE_NAME})

        # A sampled-out request still gets a trace ID; a caller's decision is followed.
        sampler = ParentBased(TraceIdRatioBased(config.TELEMETRY_SAMPLE_RATIO))
        self.tracer_provider = TracerProvider(resource=resource, sampler=sampler)
        self.tracer_provider.add_span_processor(QueryRedactor())
        self.meter_provider: MeterProvider | None = None
        self._sql_tracers: list[SqlTracer] = []
        self._redis_clients: list[Redis] = []
        self._runtime_metrics: SystemMetricsInstrumentor | None = None

        if endpoint is not None:
            span_exporter = OTLPSpanExporter(endpoint=endpoint + TRACES_PATH, timeout=EXPORT_TIMEOUT_SECONDS)
            self.tracer_provider.add_span_processor(BatchSpanProcessor(span_exporter))
            metric_exporter = OTLPMetricExporter(endpoint=endpoint + METRICS_PATH, timeout=EXPORT_TIMEOUT_SECONDS)
            self.meter_provider = MeterProvider(
                resource=resource, metric_readers=[PeriodicExportingMetricReader(metric_exporter)]
            )

    def install(self) -> None:
        """Make these providers the ones OpenTelemetry hands out, process-wide.

        FastAPI, the MCP SDK and app.core.tracing all look the providers up
        there. OpenTelemetry accepts them once per process.
        """
        trace.set_tracer_provider(self.tracer_provider)
        # Only the W3C traceparent header takes part in the contract with the other backends.
        propagate.set_global_textmap(TraceContextTextMapPropagator())
        if self.meter_provider is not None:
            metrics.set_meter_provider(self.meter_provider)

    def instrument(self, *, engine: Engine | None = None, redis: Redis | None = None) -> None:
        """Record the SQL statements of `engine` and the commands of `redis` as child spans,
        and report the connection pool and the runtime of this process as metrics.

        Does nothing while telemetry is disabled: spans nobody receives are not worth their cost.
        """
        if not self.enabled or self.meter_provider is None:
            return
        if self._runtime_metrics is None:
            self._runtime_metrics = SystemMetricsInstrumentor(config=_PROCESS_METRICS)
            self._runtime_metrics.instrument(meter_provider=self.meter_provider)
        if engine is not None:
            self._sql_tracers.append(SqlTracer(engine, self.tracer_provider.get_tracer(TRACER_NAME)))
            self.meter_provider.get_meter(TRACER_NAME).create_observable_up_down_counter(
                "db.client.connection.count",
                callbacks=[_observe_pool(engine)],
                unit="{connection}",
                description="Connections of the database pool, by state",
            )
        if redis is not None:
            # The instrumentation reports a command as its name and "?" per argument: no keys, no values.
            RedisInstrumentor.instrument_client(redis, tracer_provider=self.tracer_provider)
            self._redis_clients.append(redis)

    async def shutdown(self) -> None:
        """Send what is buffered and stop exporting, waiting at most SHUTDOWN_TIMEOUT_SECONDS.

        The flush talks to the collector, so it runs on a thread of its own: a
        collector that never answers delays the shutdown by the timeout and no more.
        """
        closer = threading.Thread(target=self._close, name="telemetry-shutdown", daemon=True)
        closer.start()
        await asyncio.to_thread(closer.join, SHUTDOWN_TIMEOUT_SECONDS)
        if closer.is_alive():
            logger.warning(f"Telemetry flush timed out after {SHUTDOWN_TIMEOUT_SECONDS} s; unsent telemetry is dropped")

    def _close(self) -> None:
        try:
            for sql_tracer in self._sql_tracers:
                sql_tracer.remove()
            for redis in self._redis_clients:
                RedisInstrumentor.uninstrument_client(redis)
            if self._runtime_metrics is not None:
                self._runtime_metrics.uninstrument()
            self.tracer_provider.shutdown()
            if self.meter_provider is not None:
                self.meter_provider.shutdown(timeout_millis=SHUTDOWN_TIMEOUT_SECONDS * 1000)
        except Exception as e:
            # Telemetry is best effort to the end: losing the last batch must not fail the shutdown.
            logger.warning(f"Telemetry shutdown failed: {type(e).__name__}")


def start_telemetry(config: Settings) -> Telemetry:
    """Build and install the telemetry of this process; call it once, before serving.

    Raises:
        ValueError: telemetry is enabled and TELEMETRY_ENDPOINT is empty or malformed.
    """
    telemetry = Telemetry(config)
    telemetry.install()
    if telemetry.enabled:
        logger.info(
            f"Telemetry enabled, service={config.TELEMETRY_SERVICE_NAME}, sampled={config.TELEMETRY_SAMPLE_RATIO}"
        )
    return telemetry
