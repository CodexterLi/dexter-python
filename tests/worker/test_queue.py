"""The Redis Streams consumer loop when Redis answers with an error."""

import asyncio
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


@pytest.fixture
def errors() -> Iterator[list[Any]]:
    records: list[Any] = []
    sink = logger.add(lambda message: records.append(message.record), level="ERROR")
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
    redis: fakeredis.FakeAsyncRedis, errors: list[Any], monkeypatch: pytest.MonkeyPatch, command: str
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
    assert len(errors) == 1
    assert str(failure) in errors[0]["message"]
    assert errors[0]["exception"].value is failure  # logged with its traceback
