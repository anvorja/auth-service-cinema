"""
Las pruebas usan un Postgres y un Redis desechables: cada corrida empieza con el esquema vacío y cada prueba vacía
las tablas y Redis.
Se fijan aquí, encima de cualquier variable o .env, para no tocar nunca la base de desarrollo.
En CI son los contenedores del job; en local, los del README (sección Pruebas).
"""
import os

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "postgresql://ci:ci@localhost:5432/ci")
os.environ["REDIS_URL"] = os.environ.get("TEST_REDIS_URL", "redis://localhost:6379/15")
# Una clave RSA nueva en cada corrida: ninguna clave privada queda en el repositorio. En una sola línea, con los
# saltos escritos como \n, como en un .env.
os.environ["JWT_PRIVATE_KEY"] = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
).decode().replace("\n", "\\n")
os.environ["KAFKA_ENABLED"] = "false"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.core import redis_client  # noqa: E402
from app.core.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models.base import Base  # noqa: E402
from app.models.outbox import OutboxEvent  # noqa: E402,F401  (registra la tabla)

PASSWORD = "Clave-segura1"


@pytest.fixture(scope="session", autouse=True)
def _esquema():
    assert engine.url.database == "ci" or "test" in engine.url.database, "Las pruebas solo corren en una base de pruebas"
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))
    Base.metadata.create_all(bind=engine)


@pytest.fixture(autouse=True)
def _limpio():
    with engine.begin() as conn:
        tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
        conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    redis_client._client = None
    redis_client._get_client().flushdb()
    yield
    redis_client._client = None


@pytest.fixture
def client():
    # Sin «with»: no arranca el lifespan (Kafka y outbox), solo la API.
    return TestClient(app)


@pytest.fixture
def db():
    with SessionLocal() as session:
        yield session


@pytest.fixture
def register(client):
    def _register(email="ana@cinemaplus.co", password=PASSWORD, phone="3001234567"):
        r = client.post("/api/v1/auth/register", json={
            "email": email, "phone": phone, "first_name": "Ana", "last_name": "Pérez", "password": password,
        })
        assert r.status_code == 201, r.text
        return r.json()
    return _register


@pytest.fixture
def login(client):
    def _login(email="ana@cinemaplus.co", password=PASSWORD, ip="10.0.0.1"):
        return client.post(
            "/api/v1/auth/login", json={"email": email, "password": password}, headers={"X-Forwarded-For": ip},
        )
    return _login


def outbox(db, topic):
    return [e.payload for e in db.query(OutboxEvent).filter(OutboxEvent.topic == topic).order_by(OutboxEvent.id)]


def bearer(token):
    return {"Authorization": f"Bearer {token}"}
