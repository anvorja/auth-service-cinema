# app/core/config.py
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from pydantic import field_validator
from pydantic_settings import BaseSettings

_MIN_KEY_BITS = 2048


class Settings(BaseSettings):
    PROJECT_NAME: str = "Auth Service"
    VERSION: str = "1.0.0"

    DATABASE_URL: str
    # Clave privada RSA (PEM) con la que solo auth firma los tokens (RS256). Los demás servicios validan con la
    # pública, que publica GET /api/v1/auth/jwks.json: ninguno puede fabricar un token. Puede venir en una sola
    # línea, con los saltos escritos como \n (así cabe en un .env).
    JWT_PRIVATE_KEY: str
    # Quién emite los tokens: los demás servicios lo exigen.
    JWT_ISSUER: str = "cinemaplus-auth"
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

    @field_validator("JWT_PRIVATE_KEY")
    @classmethod
    def _rsa_key(cls, value: str) -> str:
        """No arranca sin una clave RSA de al menos 2048 bits: con una más débil se podrían falsificar tokens."""
        pem = value.strip().replace("\\n", "\n")
        try:
            key = load_pem_private_key(pem.encode(), password=None)
        except (ValueError, TypeError) as exc:
            raise ValueError("JWT_PRIVATE_KEY no es una clave privada PEM sin contraseña") from exc
        if not isinstance(key, rsa.RSAPrivateKey) or key.key_size < _MIN_KEY_BITS:
            raise ValueError(f"JWT_PRIVATE_KEY debe ser RSA de al menos {_MIN_KEY_BITS} bits")
        return pem

    model_config = {
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "case_sensitive": True,
        "extra": "ignore",
    }


settings = Settings()
