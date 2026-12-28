"""The Redis Streams consumer loop when Redis answers with an error or a message cannot be read."""

import asyncio
import traceback
from collections.abc import Iterator
from typing import Any

import fakeredis
import pytest
from loguru import logger
from redis.exceptions import ResponseError

from app.worker.queue.base import StreamConsumer, StreamMessage


class _Inbox(StreamConsumer):
    """Hands every message it handles to the test."""

    stream_name = "inbox"
    block_ms = 10

    def __init__(self, redis: fakeredis.FakeAsyncRedis) -> None:
        super().__init__(redis)
        self.handled: asyncio.Queue[dict[str, str]] = asyncio.Queue()

    async def process(self, message: StreamMessage) -> bool:
        self.handled.put_nowait(message.data)
        return True


class _Rejecting(StreamConsumer):
    """Fails every message with an error that quotes it, and gives up on the first attempt."""

    stream_name = "rejecting"
    block_ms = 10
    max_retries = 0

    async def process(self, message: StreamMessage) -> bool:
        raise ValueError(f"cannot read {message.data}")


@pytest.fixture
def errors() -> Iterator[asyncio.Queue[Any]]:
    """The error records, in the order they are logged."""
    records: asyncio.Queue[Any] = asyncio.Queue()
    sink = logger.add(lambda message: records.put_nowait(message.record), level="ERROR")
    try:
        yield records
    finally:
        logger.remove(sink)


@pytest.fixture
def _no_pause_after_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _delay: sleep(0))


@pytest.mark.asyncio
@pytest.mark.usefixtures("_no_pause_after_an_error")
@pytest.mark.parametrize("command", ["xreadgroup", "xpending_range"])
async def test_the_consumer_survives_an_error_with_braces_in_its_text(
    redis: fakeredis.FakeAsyncRedis, errors: asyncio.Queue[Any], monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    # Braces are format fields to loguru as soon as a log call carries an extra argument: a log call
    # that raises inside its own except block ends the task, and the stream is never read again.
    failure = ResponseError("bad payload {'id': 1}")
    answer = getattr(redis, command)

    async def fail_once(*args: Any, **options: Any) -> Any:
        monkeypatch.setattr(redis, command, answer)
        raise failure

    monkeypatch.setattr(redis, command, fail_once)
    consumer = _Inbox(redis)
    await redis.xadd(consumer._stream_key, {"order": "7"})

    await consumer.start()
    try:
        async with asyncio.timeout(2):
            handled = await consumer.handled.get()
    finally:
        await consumer.stop()

    assert handled == {"order": "7"}
    error = errors.get_nowait()
    assert str(failure) in error["message"]
    assert error["exception"].value is failure  # logged with its traceback
    assert errors.empty()


@pytest.mark.asyncio
@pytest.mark.usefixtures("_no_pause_after_an_error")
async def test_the_loop_error_does_not_quote_the_message_whose_failure_could_not_be_handled(
    redis: fakeredis.FakeAsyncRedis, errors: asyncio.Queue[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Raised while the first error is being handled, the second would carry it along, and the
    # traceback of the loop error would print the text of both.
    async def refuse(*args: Any, **options: Any) -> Any:
        raise ResponseError("the dead-letter queue is full")

    consumer = _Rejecting(redis)
    await redis.xadd(consumer._stream_key, {"card": "4111"})
    monkeypatch.setattr(redis, "xadd", refuse)

    await consumer.start()
    try:
        async with asyncio.timeout(2):
            await errors.get()  # the failure of process()
            loop_error = await errors.get()
    finally:
        await consumer.stop()

    assert loop_error["message"] == "[rejecting] Consumer loop error: the dead-letter queue is full"
    assert "4111" not in "".join(traceback.format_exception(loop_error["exception"].value))


@pytest.mark.asyncio
@pytest.mark.parametrize("delivered_before", [False, True], ids=["new", "pending"])
@pytest.mark.parametrize("field", [(b"card \xff", b"4111"), (b"card", b"4111 \xff")], ids=["name", "value"])
async def test_a_message_that_is_not_utf8_goes_to_the_dlq_and_does_not_hold_up_the_next_one(
    redis: fakeredis.FakeAsyncRedis, errors: asyncio.Queue[Any], field: tuple[bytes, bytes], delivered_before: bool
) -> None:
    consumer = _Inbox(redis)
    consumer.claim_idle_ms = 0
    stream, group = consumer._stream_key, consumer._group_name
    # The bookkeeping of the DLQ wins over a field of the same name, undecoded ones included.
    unreadable = await redis.xadd(stream, dict([field, (b"_error", b"forged")]))
    await redis.xadd(stream, {"order": "7"})
    if delivered_before:  # left behind by a worker that is gone
        await redis.xgroup_create(stream, group, id="0")
        await redis.xreadgroup(group, "gone", {stream: ">"})

    await consumer.start()
    try:
        async with asyncio.timeout(2):
            handled = await consumer.handled.get()
    finally:
        await consumer.stop()

    assert handled == {"order": "7"}
    [(_, dead)] = await redis.xrange(consumer._dlq_key)
    assert dead[field[0]] == field[1]  # byte for byte
    assert dead[b"_original_id"] == unreadable
    assert b"can't decode byte 0xff" in dead[b"_error"]
    assert unreadable not in {entry["message_id"] for entry in await redis.xpending_range(stream, group, "-", "+", 10)}
    error = errors.get_nowait()
    assert "is not valid UTF-8, moved to DLQ" in error["message"]
    assert "4111" not in error["message"]
    assert errors.empty()
