"""
Telemetry: the server span of an HTTP request, what is exported and what never is,
the child spans of SQL statements and Redis commands, and the lifecycle of the exporters.

Nothing leaves the process: exporters are in-memory stand-ins.
"""

import threading
import uuid
from collections.abc import Iterator
from typing import Any, ClassVar

import fakeredis
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from loguru import logger
from opentelemetry import trace
from opentelemetry.sdk.metrics.export import MetricExporter, MetricExportResult, MetricsData
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, StatusCode
from procrastinate import App
from procrastinate.testing import InMemoryConnector
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.pool import QueuePool

from app.config.settings import Settings, settings
from app.core import telemetry as telemetry_module
from app.core.exceptions import register_exception_handlers
from app.core.telemetry import METRICS_PATH, TRACES_PATH, Telemetry, otlp_endpoint
from app.core.tracing import TRACE_HEADER, TraceContextMiddleware, get_trace_id, http_telemetry
from app.http import factory as main
from app.http import health as common_routes
from app.http.dependencies import limit_api_requests
from app.worker.queue.base import StreamConsumer, StreamMessage
from services.auth.api.dependencies import get_auth_service
from services.auth.main import app
from services.auth.main import app as auth_app
from services.auth.worker import tasks as task_app

CALLER_TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"
CALLER_SPAN_ID = "00f067aa0ba902b7"
CALLER_HEADER = f"00-{CALLER_TRACE_ID}-{CALLER_SPAN_ID}-01"

COLLECTOR = "http://collector.test:4318"


@pytest.fixture
def client() -> Iterator[TestClient]:
    # No `with` block, so the lifespan (database / Redis startup) is not run; the
    # service is replaced because building the real one opens a database session.
    app.dependency_overrides[get_auth_service] = object
    try:
        yield TestClient(app, raise_server_exceptions=False)
    finally:
        app.dependency_overrides.pop(get_auth_service)


def _server_spans(spans: InMemorySpanExporter) -> list[ReadableSpan]:
    return [span for span in spans.get_finished_spans() if span.kind is SpanKind.SERVER]


# ============ The server span ============


def test_request_yields_one_server_span_named_by_method_and_route(
    client: TestClient, spans: InMemorySpanExporter
) -> None:
    key_id = uuid.uuid7()

    client.delete(f"/api/v1/api-keys/{key_id}")

    (span,) = spans.get_finished_spans()
    assert span.kind is SpanKind.SERVER
    # The route template, not the path: a name per API key would be useless to group by.
    assert span.name == "DELETE /api/v1/api-keys/{api_key_id}"
    assert span.attributes["http.request.method"] == "DELETE"
    assert span.attributes["http.route"] == "/api/v1/api-keys/{api_key_id}"
    assert span.attributes["url.path"] == f"/api/v1/api-keys/{key_id}"
    assert span.attributes["url.scheme"] == "http"
    assert span.attributes["http.response.status_code"] == 401
    assert span.attributes["server.address"] == "testserver"
    # A client error is the client's: the span is not marked as failed.
    assert span.status.status_code is StatusCode.UNSET
    assert span.resource.attributes["service.name"] == Settings.model_fields["TELEMETRY_SERVICE_NAME"].default


def test_request_joins_the_trace_of_an_inbound_traceparent(client: TestClient, spans: InMemorySpanExporter) -> None:
    client.get("/api/v1/info", headers={TRACE_HEADER: CALLER_HEADER})

    (span,) = spans.get_finished_spans()
    assert trace.format_trace_id(span.context.trace_id) == CALLER_TRACE_ID
    assert trace.format_span_id(span.parent.span_id) == CALLER_SPAN_ID
    assert span.parent.is_remote


def test_request_without_a_traceparent_starts_a_trace(client: TestClient, spans: InMemorySpanExporter) -> None:
    client.get("/api/v1/info", headers={TRACE_HEADER: "not-a-traceparent"})

    (span,) = spans.get_finished_spans()
    assert span.parent is None
    assert span.context.trace_id != int(CALLER_TRACE_ID, 16)


def test_request_that_matches_no_route_is_named_by_its_method_alone(
    client: TestClient, spans: InMemorySpanExporter
) -> None:
    client.get("/api/v1/no-such-route/12345")

    (span,) = spans.get_finished_spans()
    assert span.name == "GET"
    assert "http.route" not in span.attributes


def test_health_is_not_traced_but_still_has_a_trace_id(
    client: TestClient, spans: InMemorySpanExporter, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []

    async def probe() -> bool:
        # What a probe does (SQL, Redis) would be a child span: there must be no recorded parent.
        seen.append(get_trace_id())
        assert not trace.get_current_span().get_span_context().trace_flags.sampled
        return True

    monkeypatch.setattr(common_routes, "check_db_health", probe)
    monkeypatch.setattr(common_routes, "check_redis_health", probe)

    response = client.get("/health", headers={TRACE_HEADER: CALLER_HEADER})

    assert response.status_code == 200
    assert spans.get_finished_spans() == ()
    assert len(seen) == 2 and len(seen[0]) == 32 and seen[0] == seen[1]


def test_unhandled_exception_marks_the_span_failed_and_is_recorded_without_its_message(
    client: TestClient, spans: InMemorySpanExporter
) -> None:
    detail = "connection to 10.0.0.5 failed for user=admin password=hunter2"

    def explode() -> None:
        raise RuntimeError(detail)

    app.dependency_overrides[limit_api_requests] = explode
    try:
        response = client.get("/api/v1/info")
    finally:
        app.dependency_overrides.pop(limit_api_requests)

    assert response.status_code == 500
    (span,) = _server_spans(spans)
    assert span.status.status_code is StatusCode.ERROR
    assert span.attributes["http.response.status_code"] == 500
    assert span.attributes["error.type"] == "RuntimeError"
    (event,) = span.events
    assert event.name == "exception"
    assert event.attributes["exception.type"] == "RuntimeError"
    assert "hunter2" not in span.to_json()


@pytest.mark.parametrize("status", [500, 503])
def test_server_error_response_marks_the_span_failed(status: int, spans: InMemorySpanExporter) -> None:
    probe = FastAPI(telemetry=http_telemetry())
    probe.add_middleware(TraceContextMiddleware)

    @probe.get("/fail", status_code=status)
    async def fail() -> dict[str, bool]:
        return {"ok": False}

    TestClient(probe).get("/fail")

    (span,) = spans.get_finished_spans()
    assert span.status.status_code is StatusCode.ERROR
    assert span.attributes["error.type"] == str(status)


# ============ What never leaves the process ============


def test_nothing_sensitive_is_exported(client: TestClient, spans: InMemorySpanExporter) -> None:
    client.post(
        "/api/v1/auth/login?state=st4te-value&code_challenge=ch4llenge-value",
        json={"username": "alice", "password": "p4ssword-value"},
        headers={
            "Authorization": "Bearer t0ken-value",
            "Cookie": "access_token=c00kie-value",
            "X-Api-Key": "k3y-value",
            "X-Api-Secret": "s3cret-value",
        },
    )

    (span,) = _server_spans(spans)
    exported = span.to_json()
    for secret in ("st4te-value", "ch4llenge-value", "p4ssword-value", "t0ken-value", "c00kie-value"):
        assert secret not in exported
    for secret in ("k3y-value", "s3cret-value", "alice"):
        assert secret not in exported
    # The query string is replaced as a whole, on every route.
    assert span.attributes["url.query"] == "REDACTED"
    assert not [name for name in span.attributes if name.startswith("http.request.header")]


# ============ Exporters: only when enabled ============


class RecordingSpanExporter(SpanExporter):
    """Stands in for the OTLP span exporter: remembers where it would send and what."""

    instances: ClassVar[list["RecordingSpanExporter"]] = []

    def __init__(self, endpoint: str, timeout: float) -> None:
        self.endpoint, self.timeout = endpoint, timeout
        self.spans: list[ReadableSpan] = []
        self.failure: Exception | None = None  # raised by export when set
        self.release: threading.Event | None = None  # export waits for it when set
        self.instances.append(self)

    def export(self, spans: Any) -> SpanExportResult:
        if self.release is not None:
            self.release.wait()
        if self.failure is not None:
            raise self.failure
        self.spans.extend(spans)
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        return None


class RecordingMetricExporter(MetricExporter):
    """Stands in for the OTLP metric exporter."""

    instances: ClassVar[list["RecordingMetricExporter"]] = []

    def __init__(self, endpoint: str, timeout: float) -> None:
        super().__init__()
        self.endpoint, self.timeout = endpoint, timeout
        self.batches: list[MetricsData] = []
        self.instances.append(self)

    def export(self, metrics_data: MetricsData, timeout_millis: float = 10_000, **kwargs: Any) -> MetricExportResult:
        self.batches.append(metrics_data)
        return MetricExportResult.SUCCESS

    def force_flush(self, timeout_millis: float = 10_000) -> bool:
        return True

    def shutdown(self, timeout_millis: float = 30_000, **kwargs: Any) -> None:
        return None

    def metric_names(self) -> set[str]:
        return {
            metric.name
            for batch in self.batches
            for resource_metrics in batch.resource_metrics
            for scope_metrics in resource_metrics.scope_metrics
            for metric in scope_metrics.metrics
        }


@pytest.fixture
def exporters(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Replace the OTLP exporters with in-memory ones, so nothing is sent anywhere."""
    monkeypatch.setattr(telemetry_module, "OTLPSpanExporter", RecordingSpanExporter)
    monkeypatch.setattr(telemetry_module, "OTLPMetricExporter", RecordingMetricExporter)
    RecordingSpanExporter.instances.clear()
    RecordingMetricExporter.instances.clear()
    yield
    RecordingSpanExporter.instances.clear()
    RecordingMetricExporter.instances.clear()


def _config(**overrides: Any) -> Settings:
    """Settings built from explicit values only, whatever the local .env or environment holds."""
    values: dict[str, Any] = {"TELEMETRY_ENABLED": True, "TELEMETRY_ENDPOINT": COLLECTOR, "TELEMETRY_SAMPLE_RATIO": 1.0}
    return Settings(_env_file=None, **(values | overrides))


def _probe(telemetry: Telemetry, **routes: Any) -> TestClient:
    """A client of an application wired to `telemetry` the way services.auth.main wires the real one."""
    probe = FastAPI(
        telemetry=http_telemetry(tracer_provider=telemetry.tracer_provider, meter_provider=telemetry.meter_provider)
    )
    register_exception_handlers(probe)
    probe.add_middleware(TraceContextMiddleware)

    @probe.get("/ping")
    async def ping() -> dict[str, str]:
        return {"trace_id": get_trace_id()}

    for path, endpoint in routes.items():
        probe.get(f"/{path}")(endpoint)
    return TestClient(probe, raise_server_exceptions=False)


@pytest.mark.asyncio
async def test_disabled_telemetry_exports_nothing_and_requests_still_have_a_trace_id(exporters: None) -> None:
    telemetry = Telemetry(_config(TELEMETRY_ENABLED=False, TELEMETRY_ENDPOINT=""))

    body = _probe(telemetry).get("/ping").json()
    telemetry.instrument(engine=create_engine("sqlite://"), redis=fakeredis.FakeAsyncRedis())
    await telemetry.shutdown()

    assert not telemetry.enabled
    assert telemetry.meter_provider is None
    assert len(body["trace_id"]) == 32 and set(body["trace_id"]) != {"0"}
    # No exporter was ever built, so there is nothing that could send.
    assert RecordingSpanExporter.instances == []
    assert RecordingMetricExporter.instances == []


@pytest.mark.asyncio
async def test_enabled_telemetry_sends_spans_and_metrics_to_the_collector(exporters: None) -> None:
    telemetry = Telemetry(_config(TELEMETRY_ENDPOINT=COLLECTOR + "/", TELEMETRY_SERVICE_NAME="dexter-test"))
    engine = create_engine("sqlite://", poolclass=QueuePool)
    redis = fakeredis.FakeAsyncRedis()
    telemetry.instrument(engine=engine, redis=redis)

    async def work() -> dict[str, bool]:
        with engine.connect() as connection:
            connection.execute(text("SELECT :needle AS found"), {"needle": "sql-parameter-value"})
        await redis.set("redis-key-name", "redis-value")
        return {"ok": True}

    _probe(telemetry, work=work).get("/work", headers={TRACE_HEADER: CALLER_HEADER})
    await telemetry.shutdown()

    (span_exporter,), (metric_exporter,) = RecordingSpanExporter.instances, RecordingMetricExporter.instances
    assert span_exporter.endpoint == COLLECTOR + TRACES_PATH == "http://collector.test:4318/v1/traces"
    assert metric_exporter.endpoint == COLLECTOR + METRICS_PATH == "http://collector.test:4318/v1/metrics"

    by_name = {span.name: span for span in span_exporter.spans}
    server, sql, redis_span = by_name["GET /work"], by_name["SELECT"], by_name["SET"]
    assert server.resource.attributes["service.name"] == "dexter-test"
    # The statement and the command are children of the request's span, in the caller's trace.
    for child in (sql, redis_span):
        assert child.kind is SpanKind.CLIENT
        assert child.parent.span_id == server.context.span_id
        assert trace.format_trace_id(child.context.trace_id) == CALLER_TRACE_ID

    # The statement text with its placeholder, never the value bound to it.
    assert sql.attributes["db.query.text"] == "SELECT ? AS found"
    assert sql.attributes["db.system.name"] == "sqlite"
    assert sql.attributes["db.operation.name"] == "SELECT"
    # The command name and one "?" per argument: neither the key nor the value.
    assert redis_span.attributes["db.statement"] == "SET ? ?"
    exported = "".join(span.to_json() for span in span_exporter.spans)
    for secret in ("sql-parameter-value", "redis-key-name", "redis-value"):
        assert secret not in exported

    names = metric_exporter.metric_names()
    assert {"http.server.request.duration", "db.client.connection.count", "process.memory.usage"} <= names


@pytest.mark.asyncio
async def test_failed_statement_is_marked_with_the_error_type_only(exporters: None) -> None:
    telemetry = Telemetry(_config())
    engine = create_engine("sqlite://")
    telemetry.instrument(engine=engine)

    with engine.connect() as connection, pytest.raises(OperationalError):
        connection.execute(text("SELECT * FROM no_such_table WHERE owner = :owner"), {"owner": "alice-value"})
    await telemetry.shutdown()

    (span,) = RecordingSpanExporter.instances[0].spans
    assert span.status.status_code is StatusCode.ERROR
    assert span.status.description is None
    assert span.attributes["error.type"] == "OperationalError"
    assert "alice-value" not in span.to_json()


@pytest.mark.asyncio
async def test_sample_ratio_zero_records_nothing_but_keeps_the_trace_id(exporters: None) -> None:
    telemetry = Telemetry(_config(TELEMETRY_SAMPLE_RATIO=0.0))

    body = _probe(telemetry).get("/ping").json()
    sampled_by_caller = _probe(telemetry).get("/ping", headers={TRACE_HEADER: CALLER_HEADER}).json()
    await telemetry.shutdown()

    assert len(body["trace_id"]) == 32
    # The caller's decision is followed: its sampled trace is recorded whatever the local ratio.
    assert sampled_by_caller["trace_id"] == CALLER_TRACE_ID
    assert [span.name for span in RecordingSpanExporter.instances[0].spans] == ["GET /ping"]


@pytest.mark.asyncio
async def test_exporter_failure_does_not_fail_requests_or_the_shutdown(exporters: None) -> None:
    telemetry = Telemetry(_config())
    RecordingSpanExporter.instances[0].failure = ConnectionError("collector is down")

    statuses = [_probe(telemetry).get("/ping").status_code for _ in range(3)]
    await telemetry.shutdown()

    assert statuses == [200, 200, 200]


@pytest.mark.asyncio
async def test_shutdown_waits_for_a_hanging_collector_no_longer_than_its_timeout(
    exporters: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(telemetry_module, "SHUTDOWN_TIMEOUT_SECONDS", 0.05)
    telemetry = Telemetry(_config())
    release = RecordingSpanExporter.instances[0].release = threading.Event()
    warnings: list[str] = []
    sink = logger.add(warnings.append, level="WARNING")
    try:
        _probe(telemetry).get("/ping")

        await telemetry.shutdown()
    finally:
        logger.remove(sink)
        release.set()

    assert any("Telemetry flush timed out" in warning for warning in warnings)


# ============ Settings ============


@pytest.mark.parametrize(
    "endpoint",
    [
        pytest.param("", id="empty"),
        pytest.param("   ", id="blank"),
        pytest.param("collector:4318", id="no-scheme"),
        pytest.param("grpc://collector:4317", id="not-http"),
        pytest.param("http://", id="no-host"),
        pytest.param("http://collector:port", id="malformed-port"),
        pytest.param("http://user:secret@collector:4318", id="credentials-in-the-url"),
        pytest.param("http://collector:4318?token=secret", id="query"),
    ],
)
def test_enabled_telemetry_refuses_an_empty_or_malformed_endpoint(endpoint: str) -> None:
    with pytest.raises(ValueError, match="TELEMETRY_ENDPOINT must be") as refusal:
        Telemetry(_config(TELEMETRY_ENDPOINT=endpoint))

    assert "secret" not in str(refusal.value), "the message must not repeat the value"


def test_disabled_telemetry_ignores_the_endpoint() -> None:
    assert otlp_endpoint(_config(TELEMETRY_ENABLED=False, TELEMETRY_ENDPOINT="not a url")) is None
    assert (
        otlp_endpoint(_config(TELEMETRY_ENDPOINT="https://otel.example.com/otlp/")) == "https://otel.example.com/otlp"
    )


def test_telemetry_is_off_by_default_and_the_ratio_is_a_share() -> None:
    defaults = {name: field.default for name, field in Settings.model_fields.items() if name.startswith("TELEMETRY_")}

    assert defaults == {
        "TELEMETRY_ENABLED": False,
        "TELEMETRY_ENDPOINT": "",
        "TELEMETRY_SERVICE_NAME": "dexter-python",
        "TELEMETRY_SAMPLE_RATIO": 1.0,
    }
    for ratio in (-0.1, 1.1):
        with pytest.raises(ValueError, match="TELEMETRY_SAMPLE_RATIO"):
            _config(TELEMETRY_SAMPLE_RATIO=ratio)


@pytest.mark.asyncio
async def test_api_refuses_to_start_with_telemetry_enabled_and_no_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    def must_not_run(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("the process went on starting")

    monkeypatch.setattr(settings, "TELEMETRY_ENABLED", True)
    monkeypatch.setattr(settings, "TELEMETRY_ENDPOINT", "")
    monkeypatch.setattr(main, "init_redis", must_not_run)

    with pytest.raises(ValueError, match="TELEMETRY_ENDPOINT"):
        async with auth_app.router.lifespan_context(auth_app):
            pass


# ============ The worker: a job run is a span ============


def _app_running(job: Any) -> App:
    """A Procrastinate app with the scheduler's worker defaults (its middleware) and one task, "nightly"."""
    app = App(connector=InMemoryConnector(), worker_defaults=task_app.worker_defaults)
    app.task(name="nightly", queue="maintenance")(job)
    return app


async def _run_one_job(app: App) -> None:
    await app.tasks["nightly"].defer_async()
    await app.run_worker_async(wait=False)


@pytest.mark.asyncio
async def test_job_run_is_a_span_of_its_own_trace(spans: InMemorySpanExporter) -> None:
    seen: dict[str, str] = {}

    async def nightly() -> None:
        seen["trace_id"] = get_trace_id()

    await _run_one_job(_app_running(nightly))

    (span,) = spans.get_finished_spans()
    assert (span.name, span.parent) == ("job nightly", None)
    assert span.attributes is not None
    assert {key: span.attributes[key] for key in ("job.name", "job.queue")} == {
        "job.name": "nightly",
        "job.queue": "maintenance",
    }
    assert isinstance(span.attributes["job.id"], int)
    assert trace.format_trace_id(span.context.trace_id) == seen["trace_id"]
    assert span.status.status_code is StatusCode.UNSET


@pytest.mark.asyncio
async def test_failed_job_run_marks_its_span_failed(spans: InMemorySpanExporter) -> None:
    # Built away from the raise: the recorded stack trace shows source lines, never messages.
    error = RuntimeError("row 42 of customer acme-value")

    async def nightly() -> None:
        raise error

    await _run_one_job(_app_running(nightly))

    (span,) = spans.get_finished_spans()
    assert span.status.status_code is StatusCode.ERROR
    assert span.attributes is not None
    assert span.attributes["error.type"] == "RuntimeError"
    assert "acme-value" not in span.to_json()


class _Orders(StreamConsumer):
    stream_name = "orders"

    def __init__(self, redis: fakeredis.FakeAsyncRedis, *, succeed: bool = True) -> None:
        super().__init__(redis)
        self.succeed = succeed

    async def process(self, message: StreamMessage) -> bool:
        return self.succeed


@pytest.mark.asyncio
async def test_consumed_message_is_a_span_that_joins_the_producers_trace(
    redis: fakeredis.FakeAsyncRedis, spans: InMemorySpanExporter
) -> None:
    consumer = _Orders(redis)

    await consumer._handle_message(b"1-0", {b"order_id": b"42", TRACE_HEADER.encode(): CALLER_HEADER.encode()})
    await consumer._handle_message(b"2-0", {b"order_id": b"43"})

    joined, own = (span for span in spans.get_finished_spans() if span.name == "process orders")
    assert joined.kind is SpanKind.CONSUMER
    assert joined.attributes["messaging.message.id"] == "1-0"
    assert joined.attributes["messaging.destination.name"] == "dexter:queue:stream:orders"
    assert trace.format_trace_id(joined.context.trace_id) == CALLER_TRACE_ID
    # A message that names no trace starts one.
    assert own.parent is None
    # The payload is not part of the span.
    assert set(joined.attributes) == {
        "messaging.system",
        "messaging.operation.type",
        "messaging.destination.name",
        "messaging.message.id",
    }


@pytest.mark.asyncio
async def test_message_that_was_not_processed_marks_its_span_failed(
    redis: fakeredis.FakeAsyncRedis, spans: InMemorySpanExporter
) -> None:
    await _Orders(redis, succeed=False)._handle_message(b"1-0", {b"order_id": b"42"})

    (span,) = (span for span in spans.get_finished_spans() if span.name == "process orders")
    assert span.status.status_code is StatusCode.ERROR
