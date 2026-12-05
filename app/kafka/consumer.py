# app/kafka/consumer.py — auth-service
#
# Consume eventos de dominio que afectan la capa de autenticación:
#   • user.deactivated → marcar usuario como inactivo en cinema_auth
#     (publicado por user-service cuando el admin desactiva o el usuario
#     elimina su propia cuenta)
#
import asyncio
import json
import logging
import ssl
from datetime import datetime, timezone
from typing import Any

from aiokafka import AIOKafkaConsumer
from aiokafka.errors import CommitFailedError
from sqlalchemy import text
from app.core.config import settings
from app.core.telemetry import consuming
from app.kafka.contracts import checked
from app.kafka.producer import enqueue, notify

logger = logging.getLogger(__name__)

_RESTART_DELAY = 10


async def _set_active(payload: dict, db_factory, active: bool) -> None:
    with db_factory() as db:
        db.execute(
            text("UPDATE users SET is_active = :active WHERE id = :uid"),
            {"active": active, "uid": int(payload["user_id"])},
        )
        db.commit()
    logger.info("Usuario %s en cinema_auth | user_id=%s", "activado" if active else "desactivado", payload["user_id"])


async def _handle_user_deactivated(payload: dict, db_factory) -> None:
    await _set_active(payload, db_factory, False)


async def _handle_user_reactivated(payload: dict, db_factory) -> None:
    await _set_active(payload, db_factory, True)


_HANDLERS = {
    "user.deactivated": _handle_user_deactivated,
    "user.reactivated": _handle_user_reactivated,
}


def _readable(raw: bytes | None) -> Any:
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None if raw is None else raw.decode("utf-8", errors="replace")


def _send_to_dlq(topic: str, raw: bytes | None, error: Exception, db_factory) -> None:
    """
    Aparta el mensaje fallido en <topic>.dlq antes de confirmar el offset. Si
    tampoco se puede guardar (base caída), lanza: el mensaje se vuelve a leer.
    """
    dlq_topic = f"{topic}.dlq"
    with db_factory() as db:
        enqueue(db, dlq_topic, {
            "original_topic": topic,
            "original_payload": _readable(raw),
            "error": str(error) or type(error).__name__,
            "failed_at": datetime.now(timezone.utc).isoformat(),
        })
        db.commit()
    notify()
    logger.warning("Mensaje apartado en la cola de errores | dlq_topic=%s", dlq_topic)


async def _commit(consumer: AIOKafkaConsumer) -> None:
    """Si el grupo se reorganizó mientras tanto, otra copia vuelve a leer el mensaje: no hay que reiniciar nada."""
    try:
        await consumer.commit()
    except CommitFailedError:
        logger.warning("El mensaje lo volverá a leer otra copia del servicio")


async def _run_consumer(db_factory) -> None:
    consumer = AIOKafkaConsumer(
        *_HANDLERS,
        bootstrap_servers=settings.KAFKA_BOOTSTRAP_SERVERS,
        security_protocol=settings.KAFKA_SECURITY_PROTOCOL,
        sasl_mechanism="PLAIN",
        sasl_plain_username=settings.KAFKA_API_KEY,
        sasl_plain_password=settings.KAFKA_API_SECRET,
        ssl_context=ssl.create_default_context(),
        group_id=settings.KAFKA_GROUP_ID,
        retry_backoff_ms=1000,  # con Kafka caído, un intento por segundo y no cientos
        request_timeout_ms=15_000,  # un nodo que muere sin avisar no contesta nunca: no esperarlo 40 s
        metadata_max_age_ms=30_000,  # cada cuánto busca temas nuevos: con el valor de fábrica tardaba 5 minutos
        auto_offset_reset="earliest",
        enable_auto_commit=False,
    )
    try:
        await consumer.start()
        logger.info("Consumidor iniciado | topics=%s", list(_HANDLERS))
        async for msg in consumer:
            with consuming(msg.topic, msg.headers):
                try:
                    await _HANDLERS[msg.topic](checked(msg.topic, msg.value), db_factory)
                except Exception as exc:
                    logger.error("Error procesando %s: %s", msg.topic, exc)
                    _send_to_dlq(msg.topic, msg.value, exc, db_factory)
            await _commit(consumer)
    finally:
        await consumer.stop()


async def start_consumer(db_factory) -> None:
    if not settings.KAFKA_ENABLED:
        logger.info("Kafka deshabilitado — consumidor no iniciado")
        return
    while True:
        try:
            await _run_consumer(db_factory)
        except Exception as exc:
            logger.error("Consumidor caído, se reinicia en %ss: %s", _RESTART_DELAY, exc)
            await asyncio.sleep(_RESTART_DELAY)
