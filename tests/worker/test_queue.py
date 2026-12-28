"""The Redis Streams consumer loop when Redis answers with an error."""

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
