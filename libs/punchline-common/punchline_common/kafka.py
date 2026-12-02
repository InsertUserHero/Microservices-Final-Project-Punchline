"""Kafka producer and consumer wrappers.

EventProducer: idempotent, acks=all, JSON values. With KAFKA_ENABLED=false it keeps
events in memory instead (used by unit tests).

EventConsumer: two modes.
  - group mode (group_id set): pods share partitions; offsets committed after handling.
  - broadcast mode (group_id=None): every pod reads every partition, commits nothing.
A handler that fails 3 times sends the message to the dlq topic and the consumer moves on.
"""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer, TopicPartition
from aiokafka.errors import KafkaConnectionError

from .events import EventEnvelope, Topics

log = logging.getLogger(__name__)

Handler = Callable[[EventEnvelope], Awaitable[None]]


def _encode(value: Any) -> bytes:
    return json.dumps(value, separators=(",", ":")).encode()


class EventProducer:
    def __init__(self, bootstrap: str, *, client_id: str, enabled: bool = True):
        self.bootstrap = bootstrap
        self.client_id = client_id
        self.enabled = enabled
        self._producer: AIOKafkaProducer | None = None
        self._pending: set[asyncio.Task] = set()
        self.sent: list[tuple[str, str | None, dict]] = []  # only used when disabled
        self.ready = not enabled

    async def start(self, attempts: int = 30) -> None:
        if not self.enabled:
            return
        for attempt in range(1, attempts + 1):
            producer = AIOKafkaProducer(
                bootstrap_servers=self.bootstrap,
                client_id=self.client_id,
                acks="all",
                enable_idempotence=True,
                key_serializer=lambda k: k.encode() if k else None,
                value_serializer=_encode,
                linger_ms=5,
            )
            try:
                await producer.start()
                self._producer = producer
                self.ready = True
                log.info("kafka producer connected to %s", self.bootstrap)
                return
            except KafkaConnectionError:
                await producer.stop()
                log.warning("kafka not reachable (attempt %d/%d), retrying", attempt, attempts)
                await asyncio.sleep(min(2 * attempt, 10))
        raise RuntimeError(f"could not connect to Kafka at {self.bootstrap}")

    async def stop(self) -> None:
        if self._pending:
            await asyncio.gather(*self._pending, return_exceptions=True)
        if self._producer:
            await self._producer.stop()
        self.ready = False

    async def send(self, topic: str, event: EventEnvelope, key: str | None = None) -> None:
        key = key if key is not None else event.room_code
        value = event.to_json()
        if not self.enabled:
            self.sent.append((topic, key, value))
            return
        if self._producer is None:
            raise RuntimeError("producer not started")
        await self._producer.send_and_wait(topic, value=value, key=key)

    async def send_raw(self, topic: str, value: dict, key: str | None = None) -> None:
        if not self.enabled:
            self.sent.append((topic, key, value))
            return
        if self._producer is None:
            raise RuntimeError("producer not started")
        await self._producer.send_and_wait(topic, value=value, key=key)

    def send_nowait(self, topic: str, event: EventEnvelope, key: str | None = None) -> None:
        """Fire-and-forget. The task is kept referenced until done so it is never garbage-collected."""
        task = asyncio.get_running_loop().create_task(self._safe_send(topic, event, key))
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)

    async def _safe_send(self, topic: str, event: EventEnvelope, key: str | None) -> None:
        try:
            await self.send(topic, event, key)
        except Exception:  # never let metrics break a request
            log.warning("failed to publish %s to %s", event.event_type, topic, exc_info=True)


class EventConsumer:
    def __init__(
        self,
        *,
        name: str,
        bootstrap: str,
        topics: list[str],
        group_id: str | None,
        producer: EventProducer,
        start_from: str = "latest",
        enabled: bool = True,
        max_attempts: int = 3,
    ):
        self.name = name
        self.bootstrap = bootstrap
        self.topics = topics
        self.group_id = group_id
        self.producer = producer
        self.start_from = start_from
        self.enabled = enabled
        self.max_attempts = max_attempts
        self._handlers: dict[str, Handler] = {}
        self._consumer: AIOKafkaConsumer | None = None
        self._task: asyncio.Task | None = None
        # Where the message being handled came from: (topic, partition, offset).
        self.current: tuple[str, int, int] | None = None
        # Optional custom commit points, {(topic, partition): next offset to read}.
        # scoring-service uses this to never commit past a vote it has not tallied.
        self.commit_offsets: Callable[[], dict[tuple[str, int], int]] | None = None
        # True once a poll comes back empty, i.e. the backlog has been read.
        # Broadcast consumers that replay history use it for /ready.
        self.caught_up = not enabled

    def on(self, event_type: str, handler: Handler) -> "EventConsumer":
        self._handlers[event_type] = handler
        return self

    async def start(self) -> None:
        if not self.enabled:
            return
        self._consumer = AIOKafkaConsumer(
            *self.topics,
            bootstrap_servers=self.bootstrap,
            group_id=self.group_id,
            client_id=self.name,
            enable_auto_commit=False,
            auto_offset_reset=self.start_from,
        )
        await self._consumer.start()
        self._task = asyncio.create_task(self._run(), name=f"consumer:{self.name}")
        log.info("consumer %s started on %s (group=%s)", self.name, self.topics, self.group_id)

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        if self._consumer:
            await self._consumer.stop()

    async def _run(self) -> None:
        assert self._consumer is not None
        while True:
            try:
                batch = await self._consumer.getmany(timeout_ms=500, max_records=500)
                if not batch:
                    self.caught_up = True
                    continue
                for tp, messages in batch.items():
                    for msg in messages:
                        self.current = (tp.topic, tp.partition, msg.offset)
                        await self.dispatch(msg.value, key=msg.key.decode() if msg.key else None)
                if self.group_id:
                    await self._commit()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("consumer %s loop error; continuing", self.name)
                await asyncio.sleep(1)

    async def _commit(self) -> None:
        assert self._consumer is not None
        if self.commit_offsets is None:
            await self._consumer.commit()
            return
        offsets = {TopicPartition(t, p): o for (t, p), o in self.commit_offsets().items()}
        # Only commit partitions this pod still owns (a rebalance may have moved some).
        owned = self._consumer.assignment()
        offsets = {tp: o for tp, o in offsets.items() if tp in owned}
        if offsets:
            await self._consumer.commit(offsets)

    async def dispatch(self, raw: bytes | dict, key: str | None = None) -> None:
        """Parse one message and run its handler with retries. Public so tests can call it."""
        try:
            data = json.loads(raw) if isinstance(raw, (bytes, str)) else raw
            event = EventEnvelope.model_validate(data)
        except Exception as exc:
            await self._dead_letter(raw, key, f"unparseable: {exc}")
            return

        handler = self._handlers.get(event.event_type)
        if handler is None:
            return
        for attempt in range(1, self.max_attempts + 1):
            try:
                await handler(event)
                return
            except Exception as exc:
                log.warning(
                    "handler failed (attempt %d/%d)", attempt, self.max_attempts,
                    extra={"event_type": event.event_type, "trace_id": event.trace_id},
                    exc_info=True,
                )
                if attempt == self.max_attempts:
                    await self._dead_letter(event.to_json(), key, repr(exc))
                else:
                    await asyncio.sleep(0.2 * attempt)

    async def _dead_letter(self, value: Any, key: str | None, error: str) -> None:
        if isinstance(value, bytes):
            value = value.decode(errors="replace")
        record = {"consumer": self.name, "error": error, "message": value}
        try:
            await self.producer.send_raw(Topics.DLQ, record, key=key)
        except Exception:
            log.error("could not write to dlq: %s", record)
