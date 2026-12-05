# app/main.py
import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from prometheus_fastapi_instrumentator import Instrumentator

from app.api.routes import router

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    import asyncio
    from app.core import redis_client
    from app.kafka.producer import run_outbox
    from app.kafka.consumer import start_consumer
    from app.core.database import BackgroundSession, one_at_a_time

    logger.info("Auth Service starting...")

    from app.models.base import Base
    from app.core.database import engine
    with one_at_a_time():
        Base.metadata.create_all(bind=engine)

    if redis_client.is_healthy():
        logger.info("Redis blacklist: connected")
    else:
        logger.warning("Redis blacklist: unavailable — logout will not invalidate tokens")

    outbox_task = asyncio.create_task(run_outbox())
    consumer_task = asyncio.create_task(start_consumer(BackgroundSession))

    yield

    consumer_task.cancel()
    try:
        await consumer_task
    except asyncio.CancelledError:
        pass
    outbox_task.cancel()
    try:
        await outbox_task
    except asyncio.CancelledError:
        pass
    logger.info("Auth Service shutting down")


app = FastAPI(
    title="Auth Service",
    version="1.0.0",
    description="Authentication and token management service",
    lifespan=lifespan,
)

# Métricas de Prometheus (latencia/conteo por endpoint) en /metrics
Instrumentator().instrument(app).expose(app)

app.add_middleware(
    CORSMiddleware,
    # Cualquier origen, pero sin credenciales: la web manda el token en Authorization, no en cookies. Con "*" y
    # credenciales, Starlette devuelve el origen que pida y cualquier sitio podría llamar con la sesión del navegador.
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router)


@app.get("/health")
def health():
    from app.core import redis_client
    return {
        "status": "healthy",
        "service": "auth-service",
        "redis_blacklist": redis_client.is_healthy(),
    }
