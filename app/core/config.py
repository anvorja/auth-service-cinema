# app/core/config.py
from pydantic import Field
from typing import Literal
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    PROJECT_NAME: str = "Auth Service"
    VERSION: str = "1.0.0"

    DATABASE_URL: str
    # Con una clave corta o vacía se podrían falsificar tokens: no arranca.
    JWT_SECRET: str = Field(min_length=32)
    JWT_ALGORITHM: Literal["HS256", "HS384", "HS512"] = "HS256"
    JWT_EXPIRE_MINUTES: int = 30

    REDIS_URL: str = ""
    # Cuántos proxies hay delante. Local y Render: 1. AWS: 3 (CloudFront, balanceador y Traefik).
    TRUSTED_PROXY_HOPS: int = 1

    # Kafka
    KAFKA_ENABLED: bool = False
    KAFKA_BOOTSTRAP_SERVERS: str = ""
    # SASL_SSL: Confluent (producción). PLAINTEXT: Kafka en Docker (desarrollo).
    KAFKA_SECURITY_PROTOCOL: str = "SASL_SSL"
    KAFKA_API_KEY: str = ""
    KAFKA_API_SECRET: str = ""
    # Default = group_id histórico de producción, sin variable nueva en Render.
    # Local lo sobreescribe con sufijo "-local" — dev y prod comparten el
    # mismo cluster de Confluent Cloud, y sin distinguir el group_id ambos
    # entornos terminan en el MISMO grupo de consumidores.
    KAFKA_GROUP_ID: str = "auth-service-group"

    EMAIL_HOST: str = "smtp.gmail.com"
    EMAIL_PORT: int = 465
    EMAIL_USER: str = ""
    EMAIL_APP_PASSWORD: str = ""

    DEBUG: bool = False

    model_config = {
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "case_sensitive": True,
        "extra": "ignore",
    }


settings = Settings()
