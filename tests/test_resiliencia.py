"""Qué pasa sin Redis y con los eventos de Kafka."""
import asyncio

import pytest

from app.core import redis_client
from app.core.config import settings
from app.core.database import SessionLocal
from app.kafka import consumer
from tests.conftest import bearer, outbox


@pytest.fixture
def sin_redis(monkeypatch):
    monkeypatch.setattr(settings, "REDIS_URL", "")
    redis_client._client = None


def test_sin_redis_se_puede_entrar_pero_no_cerrar_sesion(client, register, login, sin_redis):
    register()
    token = login().json()["access_token"]
    assert client.get("/api/v1/auth/me", headers=bearer(token)).status_code == 200
    # Sin Redis no se puede invalidar el token: se avisa en vez de decir que se cerró.
    assert client.post("/api/v1/auth/logout", headers=bearer(token)).status_code == 500


def test_sin_redis_no_se_envia_el_correo_de_cambio(client, db, register, sin_redis):
    # Su enlace no serviría: el token vive en Redis.
    register()
    client.post("/api/v1/auth/password-reset/request", json={"email": "ana@cinemaplus.co"})
    assert outbox(db, "auth.password_reset_requested") == []


def test_usuario_desactivado_en_user_service_no_puede_entrar(register, login):
    user = register()
    asyncio.run(consumer._HANDLERS["user.deactivated"]({"user_id": user["id"]}, SessionLocal))
    assert login().status_code == 401
    asyncio.run(consumer._HANDLERS["user.reactivated"]({"user_id": user["id"]}, SessionLocal))
    assert login().status_code == 200


def test_mensaje_que_falla_va_a_la_cola_de_errores(db):
    consumer._send_to_dlq("user.deactivated", b"no es json", ValueError("roto"), SessionLocal)
    [evento] = outbox(db, "user.deactivated.dlq")
    assert evento["original_payload"] == "no es json" and evento["error"] == "roto"
