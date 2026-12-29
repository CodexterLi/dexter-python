"""
Redis Stream consumer base class.

Generic Stream consumer implementation; subclasses only implement process().

Features:
- Automatic consumer group creation
- Blocking reads via XREADGROUP
- Automatic ACK of successfully processed messages
- Pending message recovery (auto-claim after restart)
- Failure retry + dead-letter queue (DLQ)
- Graceful shutdown
"""

from __future__ import annotations

import asyncio
import contextlib
import time
import traceback
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

from opentelemetry.trace import Span, SpanKind, Status, StatusCode

from app.core.logging import logger
from app.core.tracing import TRACE_HEADER, record_exception, start_span, untraced
from app.db.redis_keys import QueueKeys

if TYPE_CHECKING:
    from collections.abc import Mapping

    from redis import asyncio as aioredis
    from redis.typing import EncodableT, FieldT


@dataclass
class StreamMessage:
    """
    Stream message wrapper.

    Attributes:
        id: message ID (e.g. "1234567890123-0")
        data: message data dict
        stream: source Stream key
        retry_count: number of retries so far
        first_seen: first-processed timestamp (milliseconds)
    """

    id: str
    data: dict[str, str]
    stream: str
    retry_count: int = 0
    first_seen: int = field(default_factory=lambda: int(time.time() * 1000))


class StreamConsumer(ABC):
    """
    Redis Stream consumer base class.

    Subclasses must:
    1. Set the stream_name class attribute
    2. Implement process()

    Example:
        >>> class MyConsumer(StreamConsumer):
        ...     stream_name = "my_queue"
        ...
        ...     async def process(self, message: StreamMessage) -> bool:
        ...         print(f"Processing: {message.data}")
        ...         return True
    """

    stream_name: str
    """Queue name, used for logging and internal queue key generation (must be set by subclasses)"""

    # External Stream config (optional; used directly when set, otherwise keys are generated via QueueKeys)
    stream_key: str | None = None
    """Explicit Stream key (for external Streams, e.g. asset:events)"""

    group_name: str | None = None
    """Explicit consumer group name"""

    batch_size: int = 10
    """Number of messages read per XREADGROUP call"""

    block_ms: int = 5000
    """XREADGROUP blocking wait time (milliseconds)"""

    max_retries: int = 3
    """Max retries per message; moved to the DLQ once exceeded"""

    claim_idle_ms: int = 60000
    """Idle threshold for claiming pending messages on restart (milliseconds), default 60 seconds"""

    def __init__(
        self,
        redis: aioredis.Redis,
        *,
        instance_id: str = "0",
    ):
        """
        Initialize the consumer.

        Args:
            redis: Redis client
            instance_id: instance ID, distinguishes consumers across multi-instance deployments
        """
        self._redis = redis
        self._instance_id = instance_id
        self._running = False
        self._task: asyncio.Task[None] | None = None

        # If stream_key is set, use the external Stream; otherwise use the internal queue.
        if self.stream_key:
            self._stream_key = self.stream_key
            self._group_name = self.group_name or f"{self.stream_name}-consumer-group"
        else:
            self._stream_key = QueueKeys.stream(self.stream_name)
            self._group_name = QueueKeys.consumer_group(self.stream_name)

        # DLQ and consumer name always use internal naming.
        self._dlq_key = QueueKeys.dlq(self.stream_name)
        self._consumer_name = QueueKeys.consumer_name(self.stream_name, instance_id)

    async def start(self) -> None:
        """Start the consumer."""
        if self._running:
            logger.warning(f"[{self.stream_name}] Consumer is already running")
            return

        logger.info(f"[{self.stream_name}] Starting consumer: {self._consumer_name}")

        await self._ensure_group()

        self._running = True
        self._task = asyncio.create_task(
            self._consumer_loop(),
            name=f"consumer-{self.stream_name}",
        )

        logger.info(f"[{self.stream_name}] Consumer started")

    async def stop(self) -> None:
        """Stop the consumer."""
        if not self._running:
            return

        logger.info(f"[{self.stream_name}] Stopping consumer...")
        self._running = False

        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

        logger.info(f"[{self.stream_name}] Consumer stopped")

    @property
    def is_running(self) -> bool:
        """Whether the consumer is running."""
        return self._running

    @abstractmethod
    async def process(self, message: StreamMessage) -> bool:
        """
        Process a single message.

        Subclasses must implement this method.

        Returns:
            True on success (message is ACKed), False on failure (left pending for restart recovery, or moved to DLQ).
        """
        pass

    async def _ensure_group(self) -> None:
        """Ensure the consumer group exists."""
        try:
            await self._redis.xgroup_create(
                self._stream_key,
                self._group_name,
                id="0",
                mkstream=True,
            )
            logger.info(f"[{self.stream_name}] Created consumer group: {self._group_name}")
        except Exception as e:
            # BUSYGROUP means the group already exists; ignore it
            if "BUSYGROUP" in str(e):
                logger.debug(f"[{self.stream_name}] Consumer group already exists")
            else:
                raise

    async def _consumer_loop(self) -> None:
        """Main consume loop."""
        logger.debug(f"[{self.stream_name}] Consumer loop started")

        # Handle pending messages first (restart recovery)
        await self._claim_pending()

        group_lost = False
        while self._running:
            try:
                if group_lost:
                    await self._ensure_group()
                    group_lost = False

                # Read new messages from the Stream. Polling is kept out of the traces:
                # it would record one span per poll, around the clock.
                with untraced():
                    messages = await self._redis.xreadgroup(
                        groupname=self._group_name,
                        consumername=self._consumer_name,
                        streams={self._stream_key: ">"},
                        count=self.batch_size,
                        block=self.block_ms,
                    )

                if not messages:
                    continue

                # Process the messages. redis-py answers this shape on RESP2 and RESP3 alike,
                # [[stream, [(id, fields), ...]], ...]; its signature is a union of every protocol's.
                for _stream_key, entries in cast("list[list[Any]]", messages):
                    for msg_id, msg_data in entries:
                        await self._handle_message(msg_id, msg_data)

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.opt(exception=e).error(f"[{self.stream_name}] Consumer loop error: {e}")
                # The group goes with the data when Redis is flushed or comes back empty.
                group_lost = "NOGROUP" in str(e)
                await asyncio.sleep(1)

        logger.debug(f"[{self.stream_name}] Consumer loop stopped")

    async def _claim_pending(self) -> None:
        """Claim and process idle pending messages once at consumer startup."""
        try:
            # [{"message_id", "consumer", "time_since_delivered", "times_delivered"}, ...]
            pending = cast(
                "list[dict[str, Any]]",
                await self._redis.xpending_range(
                    self._stream_key,
                    self._group_name,
                    min="-",
                    max="+",
                    count=100,
                ),
            )

            if not pending:
                logger.debug(f"[{self.stream_name}] No pending messages")
                return

            logger.info(f"[{self.stream_name}] Found {len(pending)} pending messages")

            msg_ids = [p["message_id"] for p in pending if p["time_since_delivered"] >= self.claim_idle_ms]

            if not msg_ids:
                return

            # [(id, fields), ...]
            claimed = cast(
                "list[tuple[bytes | str, dict[Any, Any]]]",
                await self._redis.xclaim(
                    self._stream_key,
                    self._group_name,
                    self._consumer_name,
                    min_idle_time=self.claim_idle_ms,
                    message_ids=msg_ids,
                ),
            )

            logger.info(f"[{self.stream_name}] Claimed {len(claimed)} pending messages")

            for msg_id, msg_data in claimed:
                pending_info = next((p for p in pending if p["message_id"] == msg_id), None)
                retry_count = pending_info["times_delivered"] if pending_info else 0

                await self._handle_message(msg_id, msg_data, retry_count=retry_count)

        except Exception as e:
            logger.opt(exception=e).error(f"[{self.stream_name}] Failed to claim pending: {e}")

    async def _handle_message(
        self,
        msg_id: bytes | str,
        msg_data: dict[Any, Any],
        *,
        retry_count: int = 0,
    ) -> None:
        """Process one message, then ACK it, leave it pending or move it to the DLQ.

        Raises only when the consumer is being stopped. If Redis does not take the outcome, the message
        stays pending and the ones after it still get their turn.
        """
        if isinstance(msg_id, bytes):
            msg_id = msg_id.decode("utf-8")
        try:
            await self._process_and_settle(msg_id, msg_data, retry_count)
        except Exception as e:
            logger.opt(exception=e).error(
                f"[{self.stream_name}] Could not record the outcome of message {msg_id}, left pending: {e}"
            )

    async def _process_and_settle(self, msg_id: str, msg_data: dict[Any, Any], retry_count: int) -> None:
        """Decode a raw message (bytes keys/values), dispatch it to process() and record the outcome in Redis."""
        decoded_data: dict[str, str] = {}
        try:
            for k, v in msg_data.items():
                key = k.decode("utf-8") if isinstance(k, bytes) else k
                value = v.decode("utf-8") if isinstance(v, bytes) else v
                decoded_data[key] = value
        except UnicodeDecodeError as e:
            # No retry can decode it. Left pending, it would come back on every restart.
            await self._move_to_dlq(msg_id, msg_data, str(e), retry_count)
            logger.error(f"[{self.stream_name}] Message {msg_id} is not valid UTF-8, moved to DLQ: {e}")
            return

        message = StreamMessage(
            id=msg_id,
            data=decoded_data,
            stream=self._stream_key,
            retry_count=retry_count,
        )

        # Handling one message is a span. A producer that put its traceparent into the
        # message has the handling join its trace; otherwise it is a trace of its own.
        with start_span(
            f"process {self.stream_name}",
            kind=SpanKind.CONSUMER,
            attributes={
                "messaging.system": "redis",
                "messaging.operation.type": "process",
                "messaging.destination.name": self._stream_key,
                "messaging.message.id": msg_id,
            },
            traceparent=decoded_data.get(TRACE_HEADER),
        ) as span:
            error = await self._run_process(message, span)
            # Outside the try block of process(): an error of Redis says nothing about the message,
            # which may have been handled, so it must not count as a failure to process it.
            try:
                if error is None:
                    await self._redis.xack(self._stream_key, self._group_name, msg_id)
                    logger.debug(f"[{self.stream_name}] Message {msg_id} processed and ACKed")
                else:
                    await self._handle_failure(message, error)
            except Exception as e:
                record_exception(span, e)
                raise

    async def _run_process(self, message: StreamMessage, span: Span) -> str | None:
        """Run process(); returns what went wrong, or None when the message was handled."""
        try:
            if await self.process(message):
                return None
            span.set_status(Status(StatusCode.ERROR))
            return "Process returned False"
        except (Exception, asyncio.CancelledError) as e:
            task = asyncio.current_task()
            if isinstance(e, asyncio.CancelledError) and task is not None and task.cancelling():
                raise  # the consumer is being stopped; otherwise something process() awaited was cancelled
            record_exception(span, e)
            # Not the exception's message, which can quote the queue message; the DLQ keeps it.
            logger.error(
                f"[{self.stream_name}] Failed to process message {message.id}: {type(e).__qualname__}\n"
                f"{''.join(traceback.format_tb(e.__traceback__)).rstrip()}"
            )
            return str(e) or type(e).__qualname__

    async def _handle_failure(self, message: StreamMessage, error: str) -> None:
        """Move to the DLQ after max retries; otherwise leave pending for restart recovery."""
        if message.retry_count >= self.max_retries:
            await self._move_to_dlq(message.id, message.data, error, message.retry_count)
            logger.warning(
                f"[{self.stream_name}] Message {message.id} moved to DLQ after {message.retry_count} retries"
            )
        else:
            # Left pending; _claim_pending() reclaims idle pending messages on consumer restart.
            logger.debug(
                f"[{self.stream_name}] Message {message.id} left pending for restart recovery "
                f"(attempt {message.retry_count + 1}/{self.max_retries})"
            )

    async def _move_to_dlq(self, msg_id: str, fields: Mapping[Any, Any], error: str, retry_count: int) -> None:
        """Write a message to the dead-letter queue, fields as they are, then ACK it."""
        # The message's own fields first: the bookkeeping below wins over a field of the same name.
        # Undecoded fields have bytes for names, so all names are bytes here.
        dlq_data: dict[FieldT, EncodableT] = {k.encode() if isinstance(k, str) else k: v for k, v in fields.items()}
        dlq_data |= {
            b"_original_id": msg_id,
            b"_original_stream": self._stream_key,
            b"_error": error.encode(errors="backslashreplace"),  # may hold what UTF-8 cannot, a lone surrogate
            b"_retry_count": str(retry_count),
            b"_failed_at": str(int(time.time() * 1000)),
        }

        await self._redis.xadd(self._dlq_key, dlq_data)
        await self._redis.xack(self._stream_key, self._group_name, msg_id)

    async def get_status(self) -> dict[str, Any]:
        """Get consumer status as a dict."""
        try:
            stream_len = await self._redis.xlen(self._stream_key)
            pending_info = await self._redis.xpending(self._stream_key, self._group_name)
            pending_count = pending_info["pending"] if pending_info else 0
            dlq_len = await self._redis.xlen(self._dlq_key)

            return {
                "stream_name": self.stream_name,
                "consumer_name": self._consumer_name,
                "running": self._running,
                "stream_length": stream_len,
                "pending_count": pending_count,
                "dlq_length": dlq_len,
            }
        except Exception as e:
            return {
                "stream_name": self.stream_name,
                "consumer_name": self._consumer_name,
                "running": self._running,
                "error": str(e),
            }
