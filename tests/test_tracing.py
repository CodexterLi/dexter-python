"""
Tests for the trace context: joining or starting a trace from the traceparent
header, the value sent to the next service, the log context, and the spans of
work that is not an HTTP request.
"""

import re
from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from loguru import logger
from opentelemetry import trace
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, StatusCode
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from app.core.logging import add_trace_context
from app.core.tracing import (
    TRACE_HEADER,
    TraceContextMiddleware,
    get_span_id,
    get_trace_id,
    get_traceparent,
    http_telemetry,
    record_exception,
    start_span,
    untraced,
)
from services.auth.api.dependencies import get_auth_service, get_current_active_user
from services.auth.main import app

CALLER_TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"
CALLER_SPAN_ID = "00f067aa0ba902b7"
CALLER_HEADER = f"00-{CALLER_TRACE_ID}-{CALLER_SPAN_ID}-01"

TRACE_ID = re.compile(r"[0-9a-f]{32}")
SPAN_ID = re.compile(r"[0-9a-f]{16}")
TRACEPARENT = re.compile(r"00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})")


def _is_sampled(flags: str) -> bool:
    """Read the sampled bit of the trace flags; the other bits (random trace ID) are not this test's business."""
    return bool(int(flags, 16) & 0x01)


@pytest.fixture
def log_records() -> Iterator[list[dict]]:
    records: list[dict] = []
    sink_id = logger.add(lambda message: records.append(message.record), level="INFO")
    try:
        yield records
    finally:
        logger.remove(sink_id)


async def _whoami() -> dict[str, str]:
    # The patcher setup_logging() installs, applied here so the tests do not depend on it having run.
    logger.patch(add_trace_context).info("handling whoami")
    return {"trace_id": get_trace_id(), "span_id": get_span_id(), "traceparent": get_traceparent()}


def _probe_client() -> TestClient:
    probe = FastAPI(telemetry=http_telemetry())
    probe.add_middleware(TraceContextMiddleware)
    probe.get("/whoami")(_whoami)
    return TestClient(probe)


# ============ Joining and starting traces ============


@pytest.mark.parametrize(
    ("value", "joined"),
    [
        pytest.param(CALLER_HEADER, True, id="well-formed"),
        pytest.param(f"01-{CALLER_TRACE_ID}-{CALLER_SPAN_ID}-01-extra", True, id="future-version-with-extra-fields"),
        pytest.param(None, False, id="missing"),
        pytest.param("", False, id="empty"),
        pytest.param("garbage", False, id="garbage"),
        pytest.param(f"00-{CALLER_TRACE_ID}-{CALLER_SPAN_ID}", False, id="too-few-fields"),
        pytest.param(f"{CALLER_HEADER}-extra", False, id="version-00-with-extra-fields"),
        pytest.param(f"ff-{CALLER_TRACE_ID}-{CALLER_SPAN_ID}-01", False, id="version-ff"),
        pytest.param(f"00-{CALLER_TRACE_ID.upper()}-{CALLER_SPAN_ID}-01", False, id="uppercase-trace-id"),
        pytest.param(f"00-{CALLER_TRACE_ID[:31]}-{CALLER_SPAN_ID}-01", False, id="short-trace-id"),
        pytest.param(f"00-{CALLER_TRACE_ID[:31]}g-{CALLER_SPAN_ID}-01", False, id="non-hex-trace-id"),
        pytest.param(f"00-{'0' * 32}-{CALLER_SPAN_ID}-01", False, id="all-zero-trace-id"),
        pytest.param(f"00-{CALLER_TRACE_ID}-{'0' * 16}-01", False, id="all-zero-parent-id"),
        pytest.param(f"00-{CALLER_TRACE_ID}-{CALLER_SPAN_ID}-001", False, id="long-flags"),
        pytest.param(f"00-{CALLER_TRACE_ID}-zz-01", False, id="malformed-parent-id"),
    ],
)
def test_request_joins_the_callers_trace_or_starts_one(value: str | None, joined: bool) -> None:
    headers = {TRACE_HEADER: value} if value is not None else {}

    body = _probe_client().get("/whoami", headers=headers).json()

    # Untrusted input is never adopted: anything the specification calls invalid starts a new trace.
    assert TRACE_ID.fullmatch(body["trace_id"])
    assert (body["trace_id"] == CALLER_TRACE_ID) is joined
    # The span ID is always this service's own.
    assert SPAN_ID.fullmatch(body["span_id"])
    assert body["span_id"] != CALLER_SPAN_ID


def test_outbound_traceparent_names_this_services_span_in_the_same_trace() -> None:
    # The next service must be able to join the same trace and see this span as its parent.
    body = _probe_client().get("/whoami", headers={TRACE_HEADER: CALLER_HEADER}).json()

    match = TRACEPARENT.fullmatch(body["traceparent"])
    assert match is not None
    assert match.groups()[:2] == (CALLER_TRACE_ID, body["span_id"])
    assert _is_sampled(match.group(3))


@pytest.mark.parametrize(
    ("incoming", "sampled"),
    [
        pytest.param(None, True, id="a-new-trace-is-sampled"),
        pytest.param(CALLER_HEADER, True, id="a-sampled-caller-is-followed"),
        pytest.param(f"00-{CALLER_TRACE_ID}-{CALLER_SPAN_ID}-00", False, id="an-unsampled-caller-is-followed"),
    ],
)
def test_sampling_decision_is_passed_on(incoming: str | None, sampled: bool, spans: InMemorySpanExporter) -> None:
    headers = {TRACE_HEADER: incoming} if incoming is not None else {}

    body = _probe_client().get("/whoami", headers=headers).json()

    assert _is_sampled(TRACEPARENT.fullmatch(body["traceparent"]).group(3)) is sampled
    # An unsampled request keeps its trace ID for the logs and records no span.
    assert TRACE_ID.fullmatch(body["trace_id"])
    assert len(spans.get_finished_spans()) == (1 if sampled else 0)


def test_trace_context_does_not_leak_between_requests() -> None:
    client = _probe_client()

    first = client.get("/whoami").json()["trace_id"]
    second = client.get("/whoami").json()["trace_id"]

    assert first != second
    assert get_trace_id() == ""
    assert get_span_id() == ""
    assert get_traceparent() == ""


def test_request_without_a_server_span_still_gets_a_trace_id(spans: InMemorySpanExporter) -> None:
    # An application FastAPI's telemetry does not cover: the middleware alone must provide the IDs.
    async def whoami(_request: object) -> JSONResponse:
        return JSONResponse(await _whoami())

    bare = Starlette(routes=[Route("/whoami", whoami)])
    bare.add_middleware(TraceContextMiddleware)

    body = TestClient(bare).get("/whoami", headers={TRACE_HEADER: CALLER_HEADER}).json()

    assert TRACE_ID.fullmatch(body["trace_id"])
    assert SPAN_ID.fullmatch(body["span_id"])
    # Nothing records such a request, and the next service is told so.
    match = TRACEPARENT.fullmatch(body["traceparent"])
    assert match.groups()[:2] == (body["trace_id"], body["span_id"])
    assert not _is_sampled(match.group(3))
    assert spans.get_finished_spans() == ()


# ============ Logs ============


def test_log_records_carry_the_trace_and_span_ids(log_records: list[dict]) -> None:
    body = _probe_client().get("/whoami", headers={TRACE_HEADER: CALLER_HEADER}).json()

    record = next(record for record in log_records if record["message"] == "handling whoami")
    assert record["extra"]["trace_id"] == CALLER_TRACE_ID
    assert record["extra"]["span_id"] == body["span_id"]


def test_log_record_names_the_span_it_was_written_in(log_records: list[dict]) -> None:
    with start_span("outer"):
        outer = get_span_id()
        with start_span("inner"):
            inner = get_span_id()
            logger.patch(add_trace_context).info("inside the inner span")
        logger.patch(add_trace_context).info("back in the outer span")

    by_message = {record["message"]: record["extra"] for record in log_records}
    assert by_message["inside the inner span"]["span_id"] == inner
    assert by_message["back in the outer span"]["span_id"] == outer
    assert by_message["inside the inner span"]["trace_id"] == by_message["back in the outer span"]["trace_id"]


def test_log_record_outside_a_span_keeps_what_the_caller_bound(log_records: list[dict]) -> None:
    logger.patch(add_trace_context).bind(trace_id="bound-by-the-caller").info("outside any span")

    assert log_records[-1]["extra"]["trace_id"] == "bound-by-the-caller"


def test_unexpected_error_is_logged_with_the_trace_id(log_records: list[dict]) -> None:
    def explode() -> None:
        raise RuntimeError("boom")

    app.dependency_overrides[get_auth_service] = object
    app.dependency_overrides[get_current_active_user] = explode
    try:
        response = TestClient(app, raise_server_exceptions=False).get(
            "/api/v1/auth/me", headers={TRACE_HEADER: CALLER_HEADER}
        )
    finally:
        app.dependency_overrides.pop(get_current_active_user)
        app.dependency_overrides.pop(get_auth_service)

    assert response.status_code == 500
    record = next(record for record in log_records if record["message"].startswith("Unhandled exception"))
    assert record["extra"]["trace_id"] == CALLER_TRACE_ID
    assert SPAN_ID.fullmatch(record["extra"]["span_id"])


# ============ Spans of work that is not an HTTP request ============


def test_start_span_starts_a_trace_of_its_own(spans: InMemorySpanExporter) -> None:
    with start_span("job cleanup", attributes={"job.id": "cleanup"}):
        trace_id, span_id = get_trace_id(), get_span_id()

    (span,) = spans.get_finished_spans()
    assert (span.name, span.kind, span.parent) == ("job cleanup", SpanKind.INTERNAL, None)
    assert span.attributes == {"job.id": "cleanup"}
    assert trace.format_trace_id(span.context.trace_id) == trace_id
    assert trace.format_span_id(span.context.span_id) == span_id
    assert get_trace_id() == ""


@pytest.mark.parametrize(
    ("traceparent", "joined"),
    [
        pytest.param(CALLER_HEADER, True, id="joins-the-producers-trace"),
        pytest.param("garbage", False, id="starts-a-trace-when-malformed"),
        pytest.param(None, False, id="starts-a-trace-when-absent"),
    ],
)
def test_start_span_joins_the_trace_a_producer_sent_along(
    traceparent: str | None, joined: bool, spans: InMemorySpanExporter
) -> None:
    with start_span("process orders", kind=SpanKind.CONSUMER, traceparent=traceparent):
        pass

    (span,) = spans.get_finished_spans()
    assert (trace.format_trace_id(span.context.trace_id) == CALLER_TRACE_ID) is joined
    assert (span.parent is not None and trace.format_span_id(span.parent.span_id) == CALLER_SPAN_ID) is joined


def test_record_exception_reports_type_and_location_but_never_the_message(spans: InMemorySpanExporter) -> None:
    # The message arrives in a variable, as real ones do: the stack trace quotes source lines, not values.
    detail = "no row for email alice@example.com / token sk-live-123"

    def fail() -> None:
        raise LookupError(detail)

    with start_span("job cleanup") as span:
        try:
            fail()
        except LookupError as e:
            record_exception(span, e)

    (finished,) = spans.get_finished_spans()
    (event,) = finished.events
    assert finished.status.status_code is StatusCode.ERROR
    assert finished.status.description is None
    assert finished.attributes["error.type"] == "LookupError"
    assert event.name == "exception"
    assert set(event.attributes) == {"exception.type", "exception.stacktrace"}
    assert event.attributes["exception.type"] == "LookupError"
    assert "in fail" in event.attributes["exception.stacktrace"]
    assert "alice@example.com" not in finished.to_json()
    assert "sk-live-123" not in finished.to_json()


def test_untraced_block_gets_a_trace_id_and_drops_its_spans(spans: InMemorySpanExporter) -> None:
    with untraced():
        trace_id = get_trace_id()
        with start_span("PING"):
            child_trace_id = get_trace_id()

    assert TRACE_ID.fullmatch(trace_id)
    assert child_trace_id == trace_id
    assert spans.get_finished_spans() == ()
    assert get_trace_id() == ""
