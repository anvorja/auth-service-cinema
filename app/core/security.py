# app/core/security.py
"""
Tokens firmados con RS256: solo auth tiene la clave privada. Los demás servicios validan con la pública, que se
publica como JWKS en GET /api/v1/auth/jwks.json. El kid (huella RFC 7638 de la clave) dice con cuál se firmó cada uno:
al rotar la clave, el JWKS puede publicar la nueva y la anterior a la vez.
"""
import base64
import hashlib
import json
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

import jwt
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from passlib.context import CryptContext

from .config import settings

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

ALGORITHM = "RS256"
_REFRESH_TOKEN_EXPIRE_DAYS = 7
_REFRESH_TYPE_CLAIM = "refresh"

_private_key = load_pem_private_key(settings.JWT_PRIVATE_KEY.encode(), password=None)
_public_key = _private_key.public_key()


def _public_jwk() -> dict:
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(_public_key))
    # RFC 7638: la huella usa solo e, kty y n, en ese orden y sin espacios.
    canonical = json.dumps({k: jwk[k] for k in ("e", "kty", "n")}, separators=(",", ":"))
    kid = base64.urlsafe_b64encode(hashlib.sha256(canonical.encode()).digest()).rstrip(b"=").decode()
    return {**jwk, "kid": kid, "use": "sig", "alg": ALGORITHM}


PUBLIC_JWK = _public_jwk()


def jwks() -> dict:
    """Lo que publica GET /api/v1/auth/jwks.json."""
    return {"keys": [PUBLIC_JWK]}


def _sign(subject: str, token_type: str, expire: datetime) -> str:
    # jti hace único cada token: sin él, dos de la misma persona en el mismo segundo salían iguales, y cerrar uno (o
    # ponerlo en la lista negra al cambiar la contraseña) cerraba también el otro. Los demás servicios lo ignoran.
    claims = {"exp": expire, "iat": datetime.now(timezone.utc), "sub": subject, "type": token_type,
              "iss": settings.JWT_ISSUER, "jti": secrets.token_urlsafe(16)}
    return jwt.encode(claims, _private_key, algorithm=ALGORITHM, headers={"kid": PUBLIC_JWK["kid"]})


def create_access_token(subject: str, expires_delta: Optional[timedelta] = None) -> str:
    expire = datetime.now(timezone.utc) + (expires_delta or timedelta(minutes=settings.JWT_EXPIRE_MINUTES))
    return _sign(subject, "access", expire)


def create_refresh_token(subject: str) -> str:
    """
    Issue a refresh token with 7-day TTL.
    Claims include type='refresh' so it cannot be used as an access token.
    """
    return _sign(subject, _REFRESH_TYPE_CLAIM, datetime.now(timezone.utc) + timedelta(days=_REFRESH_TOKEN_EXPIRE_DAYS))


def decode_token(token: str) -> Optional[dict]:
    """Return full payload or None on invalid/expired token. Solo RS256: un token con otro algoritmo no pasa."""
    try:
        return jwt.decode(token, _public_key, algorithms=[ALGORITHM], issuer=settings.JWT_ISSUER,
                          options={"require": ["exp", "sub", "type", "iss"]})
    except jwt.InvalidTokenError:
        return None


def decode_refresh_token(token: str) -> Optional[str]:
    """
    Validate a refresh token and return the subject (email).
    Returns None if invalid, expired, or not a refresh token.
    """
    payload = decode_token(token)
    if not payload:
        return None
    if payload.get("type") != _REFRESH_TYPE_CLAIM:
        return None
    return payload.get("sub")


def verify_password(plain: str, hashed: str) -> bool:
    return pwd_context.verify(plain, hashed)


def get_password_hash(password: str) -> str:
    return pwd_context.hash(password)
