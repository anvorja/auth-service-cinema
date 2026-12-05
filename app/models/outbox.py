# app/models/outbox.py
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, DateTime, Engine, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class OutboxEvent(Base):
    """
    Evento pendiente de publicar en Kafka. Se guarda en la misma transacción
    que el cambio que anuncia: si Kafka está caído, se publica cuando vuelva.
    Al publicarse se borra: puede llevar datos personales.
    """
    __tablename__ = "auth_outbox"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    topic: Mapped[str] = mapped_column(String(120), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    # La traza de quien lo generó (traceparent): sale como encabezado de Kafka y el consumidor la continúa.
    trace_context: Mapped[dict[str, str] | None] = mapped_column(JSON, nullable=True)


def upgrade_outbox(engine: Engine) -> None:
    """create_all no agrega columnas a una tabla que ya existe."""
    with engine.begin() as conn:
        conn.execute(text(f"ALTER TABLE {OutboxEvent.__tablename__} ADD COLUMN IF NOT EXISTS trace_context JSON"))
