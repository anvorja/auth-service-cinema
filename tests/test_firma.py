"""Los tokens se firman con RS256 y solo auth tiene la clave privada: los demás servicios validan con el JWKS."""
import base64
import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from pydantic import ValidationError

from app.core import security
from app.core.config import Settings
from tests.conftest import bearer


def _claims(email="ana@cinemaplus.co"):
    return {"sub": email, "type": "access", "iss": "cinemaplus-auth",
            "exp": datetime.now(timezone.utc) + timedelta(minutes=30)}


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def test_el_jwks_publica_la_clave_que_valida_los_tokens(client, register, login):
    register()
    token = login().json()["access_token"]
    r = client.get("/api/v1/auth/jwks.json")
    assert r.status_code == 200 and "max-age" in r.headers["cache-control"]
    [key] = r.json()["keys"]
    assert (key["kty"], key["alg"], key["use"]) == ("RSA", "RS256", "sig")
    assert "d" not in key and "p" not in key  # nada de la parte privada
    assert jwt.get_unverified_header(token)["kid"] == key["kid"]
    claims = jwt.decode(token, jwt.PyJWK(key).key, algorithms=["RS256"], issuer="cinemaplus-auth")
    assert claims["type"] == "access"


def test_un_token_firmado_con_otra_clave_no_abre_la_cuenta(client, register):
    email = register()["email"]
    otra = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    falso = jwt.encode(_claims(email), otra, algorithm="RS256", headers={"kid": security.PUBLIC_JWK["kid"]})
    assert client.get("/api/v1/auth/me", headers=bearer(falso)).status_code == 401


def test_un_token_hs256_firmado_con_la_clave_publica_no_abre_la_cuenta(client, register):
    """La confusión de algoritmos: quien tiene la clave pública no puede firmar un HS256 que pase."""
    email = register()["email"]
    publica = security._public_key.public_bytes(serialization.Encoding.PEM,
                                                serialization.PublicFormat.SubjectPublicKeyInfo)
    cabecera = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    cuerpo = _b64(json.dumps({**_claims(email), "exp": int(_claims()["exp"].timestamp())}).encode())
    firma = _b64(hmac.new(publica, f"{cabecera}.{cuerpo}".encode(), hashlib.sha256).digest())
    assert client.get("/api/v1/auth/me", headers=bearer(f"{cabecera}.{cuerpo}.{firma}")).status_code == 401


def test_un_token_de_otro_emisor_no_abre_la_cuenta(client, register):
    email = register()["email"]
    ajeno = jwt.encode({**_claims(email), "iss": "otro"}, security._private_key, algorithm="RS256")
    assert client.get("/api/v1/auth/me", headers=bearer(ajeno)).status_code == 401


def _pem(key) -> str:
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption()).decode()


@pytest.mark.parametrize("clave", [
    "",
    "no es una clave",
    _pem(rsa.generate_private_key(public_exponent=65537, key_size=1024)),
    _pem(ec.generate_private_key(ec.SECP256R1())),
])
def test_no_arranca_sin_una_clave_rsa_de_2048_bits(monkeypatch, clave):
    monkeypatch.setenv("JWT_PRIVATE_KEY", clave)
    with pytest.raises(ValidationError):
        Settings()
