"""The Redis Streams consumer when something fails: Redis, a message that cannot be read, or process()."""

import asyncio
import traceback
from collections.abc import Iterator
from typing import Any

import fakeredis
import pytest
from loguru import logger
from redis.exceptions import ConnectionError as RedisConnectionError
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
async def test_the_log_does_not_quote_a_message_that_failed(
    redis: fakeredis.FakeAsyncRedis, errors: asyncio.Queue[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refuse(*args: Any, **options: Any) -> Any:
        raise ResponseError("the dead-letter queue is full")

    consumer = _Rejecting(redis)
    await redis.xadd(consumer._stream_key, {"card": "4111"})
    monkeypatch.setattr(redis, "xadd", refuse)

    await consumer.start()
    try:
        async with asyncio.timeout(2):
            failure = await errors.get()
            # Raised while the first error is being handled, this one would carry it along, and its
            # traceback would print the text of both.
            unsettled = await errors.get()
    finally:
        await consumer.stop()

    assert "Failed to process message" in failure["message"]
    assert "ValueError" in failure["message"]
    assert "in process" in failure["message"]  # where it was raised
    assert "left pending: the dead-letter queue is full" in unsettled["message"]
    logged = [failure["message"], unsettled["message"], *traceback.format_exception(unsettled["exception"].value)]
    assert "4111" not in "".join(logged)


class _Scripted(StreamConsumer):
    """Does with each message what its "do" field says; gives up on the first attempt."""

    stream_name = "scripted"
    block_ms = 10
    max_retries = 0

    def __init__(self, redis: fakeredis.FakeAsyncRedis) -> None:
        super().__init__(redis)
        self.handled: asyncio.Queue[str] = asyncio.Queue()

    async def process(self, message: StreamMessage) -> bool:
        action = message.data["do"]
        self.handled.put_nowait(action)
        if action == "await a cancelled task":
            task = asyncio.create_task(asyncio.sleep(0))
            task.cancel()
            await task
        if action == "raise what UTF-8 cannot encode":
            raise ValueError("cannot read \udcff")
        if action == "wait":
            await asyncio.Event().wait()
        return action != "fail"

    async def run(self, *actions: str) -> None:
        """Consume one message per action, and stop once the last one was started."""
        for action in actions:
            await self._redis.xadd(self._stream_key, {"do": action})
        await self.start()
        try:
            async with asyncio.timeout(2):
                while await self.handled.get() != actions[-1]:
                    pass
        finally:
            await self.stop()

    async def dead(self) -> list[bytes]:
        return [fields[b"do"] for _, fields in await self._redis.xrange(self._dlq_key)]


@pytest.mark.asyncio
@pytest.mark.parametrize("delivered_before", [False, True], ids=["new", "pending"])
@pytest.mark.parametrize(
    ("action", "error"),
    [
        ("await a cancelled task", b"CancelledError"),
        ("raise what UTF-8 cannot encode", b"cannot read \\udcff"),
    ],
)
async def test_whatever_process_raises_fails_the_message_and_not_the_consumer(
    redis: fakeredis.FakeAsyncRedis, action: str, error: bytes, delivered_before: bool
) -> None:
    consumer = _Scripted(redis)
    consumer.claim_idle_ms = 0
    if delivered_before:  # left behind by a worker that is gone
        await redis.xadd(consumer._stream_key, {"do": action})
        await redis.xgroup_create(consumer._stream_key, consumer._group_name, id="0")
        await redis.xreadgroup(consumer._group_name, "gone", {consumer._stream_key: ">"})
        await consumer.run("last")
    else:
        await consumer.run(action, "last")

    assert await consumer.dead() == [action.encode()]
    [(_, fields)] = await redis.xrange(consumer._dlq_key)
    assert fields[b"_error"] == error


@pytest.mark.asyncio
async def test_a_message_being_processed_when_the_consumer_stops_stays_pending(
    redis: fakeredis.FakeAsyncRedis, errors: asyncio.Queue[Any]
) -> None:
    consumer = _Scripted(redis)

    await consumer.run("wait")

    assert await consumer.dead() == []
    assert (await redis.xpending(consumer._stream_key, consumer._group_name))["pending"] == 1
    assert errors.empty()


@pytest.mark.asyncio
@pytest.mark.parametrize(("action", "dead"), [("succeed", []), ("fail", [b"fail"])])
async def test_a_failed_ack_does_not_count_as_a_failure_to_process(
    redis: fakeredis.FakeAsyncRedis,
    errors: asyncio.Queue[Any],
    monkeypatch: pytest.MonkeyPatch,
    action: str,
    dead: list[bytes],
) -> None:
    acknowledge = redis.xack

    async def fail_once(*args: Any) -> Any:
        monkeypatch.setattr(redis, "xack", acknowledge)
        raise RedisConnectionError("connection lost")

    monkeypatch.setattr(redis, "xack", fail_once)
    consumer = _Scripted(redis)

    await consumer.run(action, "last")  # the rest of the batch gets its turn

    assert await consumer.dead() == dead
    assert (await redis.xpending(consumer._stream_key, consumer._group_name))["pending"] >= 1
    assert "left pending: connection lost" in errors.get_nowait()["message"]
    assert errors.empty()


@pytest.mark.asyncio
@pytest.mark.usefixtures("_no_pause_after_an_error")
async def test_a_consumer_group_lost_with_the_data_of_redis_is_created_again(redis: fakeredis.FakeAsyncRedis) -> None:
    consumer = _Inbox(redis)
    await consumer.start()
    try:
        async with asyncio.timeout(2):
            await redis.xadd(consumer._stream_key, {"order": "7"})
            await consumer.handled.get()
            await redis.flushall()
            await redis.xadd(consumer._stream_key, {"order": "8"})
            handled = await consumer.handled.get()
    finally:
        await consumer.stop()

    assert handled == {"order": "8"}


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
