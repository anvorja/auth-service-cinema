# app/kafka/producer.py — publica en Kafka lo que los casos de uso dejan en la outbox.
import asyncio
import json
import logging
import ssl
from typing import Any

from aiokafka import AIOKafkaProducer
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.telemetry import kafka_headers, trace_context
from app.core.database import BackgroundSession
from app.models.outbox import OutboxEvent

logger = logging.getLogger(__name__)

# Cada cuánto se revisa la outbox si nadie avisa (y cada cuánto se reintenta con Kafka caído).
_POLL_SECONDS = 3
_SEND_TIMEOUT_SECONDS = 10
_BATCH = 50
# Clave arbitraria pero fija: solo una réplica publica a la vez, para no desordenar.
_LOCK_KEY = 72_005_002

_producer: AIOKafkaProducer | None = None
_wake = asyncio.Event()
_loop: asyncio.AbstractEventLoop | None = None


def enqueue(db: Session, topic: str, payload: dict[str, Any]) -> None:
    """Deja el evento en la transacción de quien llama; sale después de su commit."""
    db.add(OutboxEvent(topic=topic, payload=json.loads(json.dumps(payload, default=str)), trace_context=trace_context()))


def key_of(topic: str, payload: dict[str, Any]) -> bytes | None:
    """Los eventos de un usuario van con su id: caen en la misma partición y llegan en el orden en que se publicaron."""
    user_id = payload.get("user_id", payload.get("id")) if topic.startswith("user.") else None
    return None if user_id is None else str(user_id).encode()


def notify() -> None:
    """Publica ya, sin esperar a la siguiente revisión. Se llama después del commit."""
    if _loop is not None:
        _loop.call_soon_threadsafe(_wake.set)


async def _get_producer() -> AIOKafkaProducer:
    global _producer
    if _producer is None:
        producer = AIOKafkaProducer(
            bootstrap_servers=settings.KAFKA_BOOTSTRAP_SERVERS,
            security_protocol=settings.KAFKA_SECURITY_PROTOCOL,
            sasl_mechanism="PLAIN",
            sasl_plain_username=settings.KAFKA_API_KEY,
            sasl_plain_password=settings.KAFKA_API_SECRET,
            ssl_context=ssl.create_default_context(),
            value_serializer=lambda v: json.dumps(v).encode("utf-8"),
            acks="all",
            request_timeout_ms=5000,  # un nodo que muere sin avisar no contesta nunca: no esperarlo 40 s
            enable_idempotence=True,
            retry_backoff_ms=1000,
        )
        try:
            await producer.start()
        except BaseException:
            await producer.stop()
            raise
        _producer = producer
    return _producer


async def _close_producer() -> None:
    global _producer
    producer, _producer = _producer, None
    if producer is not None:
        try:
            await asyncio.wait_for(producer.stop(), _SEND_TIMEOUT_SECONDS)
        except Exception as exc:
            logger.warning("El productor de Kafka no cerró bien: %s", exc)


async def _publish_pending() -> int:
    """Publica en orden. Al menos una vez: un evento puede repetirse, nunca perderse."""
    with BackgroundSession() as db:
        if not db.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": _LOCK_KEY}):
            return 0
        events = db.scalars(
            select(OutboxEvent).order_by(OutboxEvent.id).limit(_BATCH)
        ).all()
        try:
            for event in events:
                producer = await _get_producer()
                key = key_of(event.topic, event.payload)
                headers = kafka_headers(event.trace_context or {})
                await asyncio.wait_for(producer.send_and_wait(event.topic, event.payload, key=key, headers=headers),
                                       _SEND_TIMEOUT_SECONDS)
                logger.info("Evento publicado | topic=%s | id=%s", event.topic, event.id)
                db.delete(event)
        finally:
            db.commit()
        return len(events)


async def run_outbox() -> None:
    global _loop
    _loop = asyncio.get_running_loop()
    if not settings.KAFKA_ENABLED:
        logger.info("Kafka deshabilitado — la outbox no se publica")
        return
    try:
        while True:
            _wake.clear()
            try:
                if await _publish_pending() == _BATCH:
                    continue
            except Exception as exc:
                logger.error("No se pudo publicar en Kafka, se reintenta: %r", exc)
                await _close_producer()
            try:
                await asyncio.wait_for(_wake.wait(), _POLL_SECONDS)
            except TimeoutError:
                pass
    finally:
        await _close_producer()
