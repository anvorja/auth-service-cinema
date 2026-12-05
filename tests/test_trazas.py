"""La traza de una petición sigue por Kafka: el id vuelve al cliente, se guarda con el evento y el consumidor lo continúa."""
import asyncio
import logging

from app.core import telemetry
from app.kafka import producer
from app.models.outbox import OutboxEvent

TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"
TRACEPARENT = f"00-{TRACE_ID}-00f067aa0ba902b7-01"


class _Producer:
    def __init__(self):
        self.sent = []

    async def send_and_wait(self, topic, value, key=None, headers=None):
        self.sent.append((topic, dict(headers or [])))


def test_la_respuesta_trae_el_id_de_la_peticion(client, register):
    r = client.post("/api/v1/auth/login", json={"email": "nadie@cinemaplus.co", "password": "x"})
    request_id = r.headers[telemetry.REQUEST_ID_HEADER]
    assert len(request_id) == 32 and int(request_id, 16)


def test_continua_la_traza_que_llega_y_la_guarda_con_el_evento(client, db):
    r = client.post("/api/v1/auth/register", headers={"traceparent": TRACEPARENT}, json={
        "email": "ana@cinemaplus.co", "phone": "3001234567", "first_name": "Ana", "last_name": "Pérez",
        "password": "Clave-segura1",
    })
    assert r.status_code == 201, r.text
    assert r.headers[telemetry.REQUEST_ID_HEADER] == TRACE_ID
    event = db.query(OutboxEvent).filter(OutboxEvent.topic == "user.registered").one()
    assert TRACE_ID in event.trace_context["traceparent"]


def test_el_evento_sale_a_kafka_con_la_traza_de_la_peticion(client, register, monkeypatch):
    client.post("/api/v1/auth/register", headers={"traceparent": TRACEPARENT}, json={
        "email": "ana@cinemaplus.co", "phone": "3001234567", "first_name": "Ana", "last_name": "Pérez",
        "password": "Clave-segura1",
    })
    fake = _Producer()

    async def _get_producer():
        return fake
    monkeypatch.setattr(producer, "_get_producer", _get_producer)

    asyncio.run(producer._publish_pending())

    topic, headers = fake.sent[0]
    assert topic == "user.registered"
    assert TRACE_ID in headers["traceparent"].decode()


def test_un_evento_sin_traza_sale_sin_encabezados(db, monkeypatch):
    db.add(OutboxEvent(topic="user.registered", payload={"user_id": 1}))
    db.commit()
    fake = _Producer()

    async def _get_producer():
        return fake
    monkeypatch.setattr(producer, "_get_producer", _get_producer)

    asyncio.run(producer._publish_pending())

    assert fake.sent == [("user.registered", {})]


def test_el_consumidor_continua_la_traza_y_la_pone_en_los_logs(caplog):
    caplog.handler.addFilter(telemetry._TraceIdFilter())
    with caplog.at_level(logging.INFO), telemetry.consuming("user.deactivated", [("traceparent", TRACEPARENT.encode())]):
        assert telemetry.current_trace_id() == TRACE_ID
        logging.getLogger("prueba").info("procesando")
    assert caplog.records[-1].trace_id == TRACE_ID


def test_un_mensaje_sin_traza_empieza_una_nueva():
    with telemetry.consuming("user.deactivated", None):
        assert telemetry.current_trace_id() not in (None, TRACE_ID)


def test_agrega_la_columna_a_una_outbox_que_ya_existia(db):
    from sqlalchemy import text

    from app.core.database import engine
    from app.models.outbox import upgrade_outbox
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE auth_outbox DROP COLUMN trace_context"))

    upgrade_outbox(engine)
    upgrade_outbox(engine)  # Cada arranque la vuelve a pedir: no debe fallar si ya está.

    db.add(OutboxEvent(topic="user.registered", payload={"user_id": 1}, trace_context={"traceparent": TRACEPARENT}))
    db.commit()
