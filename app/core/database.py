# app/core/database.py
from contextlib import contextmanager

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from .config import settings

engine = create_engine(
    settings.DATABASE_URL,
    pool_pre_ping=True,
    pool_recycle=300,
    pool_size=5,
    max_overflow=10,
    echo=settings.DEBUG,
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# Kafka y las demás tareas de fondo corren en el hilo que atiende la red: con conexiones propias nunca tienen que esperar
# a que una petición suelte la suya, lo que detendría todo el servicio.
BackgroundSession = sessionmaker(
    autocommit=False,
    autoflush=False,
    bind=create_engine(settings.DATABASE_URL, pool_pre_ping=True, pool_recycle=300),
)


@contextmanager
def one_at_a_time():
    """Solo una copia del servicio prepara la base a la vez."""
    with engine.begin() as connection:
        connection.execute(text("SELECT pg_advisory_xact_lock(72000001)"))
        yield


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
