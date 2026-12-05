"""Registro, inicio de sesión, cierre de sesión y tokens."""
from app.core.config import settings
from tests.conftest import PASSWORD, bearer, outbox


def test_registro_guarda_el_usuario_y_su_evento(client, db, register):
    user = register()
    assert user["role"] == "customer" and user["full_name"] == "Ana Pérez"
    [evento] = outbox(db, "user.registered")
    assert evento["id"] == user["id"] and evento["email"] == "ana@cinemaplus.co"


def test_registro_rechaza_correo_repetido_y_celular_invalido(client, register):
    register()
    datos = {"email": "ana@cinemaplus.co", "phone": "3001234567", "first_name": "A", "last_name": "B", "password": PASSWORD}
    assert client.post("/api/v1/auth/register", json=datos).status_code == 400
    datos |= {"email": "otra@cinemaplus.co", "phone": "1234567890"}
    assert client.post("/api/v1/auth/register", json=datos).status_code == 400


def test_login_entrega_tokens_que_abren_me(client, register, login):
    register()
    r = login()
    assert r.status_code == 200
    body = r.json()
    assert body["user"]["firstName"] == "Ana"
    me = client.get("/api/v1/auth/me", headers=bearer(body["access_token"]))
    assert me.status_code == 200 and me.json()["email"] == "ana@cinemaplus.co"


def test_contrasena_errada_avisa_cuantos_intentos_quedan(register, login):
    register()
    r = login(password="otra")
    assert r.status_code == 401 and "2 intento(s)" in r.json()["detail"]


def test_tercer_fallo_envia_el_correo_para_cambiar_la_contrasena(db, register, login):
    register()
    for _ in range(3):
        r = login(password="otra")
    assert "hemos enviado un correo" in r.json()["detail"]
    [evento] = outbox(db, "auth.password_reset_requested")
    assert evento["user_email"] == "ana@cinemaplus.co" and evento["reset_token"]
    # Uno cada 15 minutos: más fallos no mandan más correos.
    login(password="otra")
    assert len(outbox(db, "auth.password_reset_requested")) == 1


def test_quien_ataca_desde_un_lugar_no_deja_fuera_al_dueno(register, login):
    register()
    for _ in range(5):
        login(password="otra", ip="66.6.6.6")
    assert login(ip="66.6.6.6").status_code == 429
    assert login(ip="10.0.0.1").status_code == 200


def test_la_ip_es_la_que_puso_nuestro_primer_proxy(register, login, monkeypatch):
    # Con 1 proxy, la última de la lista. Lo anterior lo escribe el cliente y puede cambiarlo en cada intento.
    register()
    for i in range(5):
        login(password="otra", ip=f"1.1.1.{i}, 66.6.6.6")
    assert login(ip="9.9.9.9, 66.6.6.6").status_code == 429
    monkeypatch.setattr(settings, "TRUSTED_PROXY_HOPS", 2)
    assert login(ip="9.9.9.9, 66.6.6.6").status_code == 200


def test_logout_invalida_el_token(client, register, login):
    register()
    token = login().json()["access_token"]
    assert client.post("/api/v1/auth/logout", headers=bearer(token)).status_code == 200
    assert client.get("/api/v1/auth/me", headers=bearer(token)).status_code == 401


def test_logout_all_cierra_todas_las_sesiones(client, register, login):
    register()
    sesiones = [login().json() for _ in range(2)]
    r = client.post("/api/v1/auth/logout-all", headers=bearer(sesiones[0]["access_token"]))
    assert r.status_code == 200
    for s in sesiones:
        assert client.get("/api/v1/auth/me", headers=bearer(s["access_token"])).status_code == 401
        # Tampoco sirve el refresh: si no, la sesión revive.
        assert client.post("/api/v1/auth/refresh", json={"refresh_token": s["refresh_token"]}).status_code == 401


def test_refresh_entrega_un_access_nuevo(client, register, login):
    register()
    refresh = login().json()["refresh_token"]
    r = client.post("/api/v1/auth/refresh", json={"refresh_token": refresh})
    assert r.status_code == 200
    assert client.get("/api/v1/auth/me", headers=bearer(r.json()["access_token"])).status_code == 200


def test_cada_token_sirve_solo_para_lo_suyo(client, register, login):
    register()
    tokens = login().json()
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["access_token"]}).status_code == 401
    # El refresh dura 7 días: no puede abrir la API como si fuera un access.
    assert client.get("/api/v1/auth/me", headers=bearer(tokens["refresh_token"])).status_code == 401


def test_token_falso_o_sin_cabecera(client):
    assert client.get("/api/v1/auth/me", headers=bearer("no-es-un-jwt")).status_code == 401
    assert client.get("/api/v1/auth/me").status_code in (401, 403)


def test_verify_token_para_los_demas_servicios(client, register, login):
    register()
    token = login().json()["access_token"]
    r = client.get("/api/v1/auth/verify-token", headers=bearer(token))
    assert r.json() == {"valid": True, "user_id": 1, "email": "ana@cinemaplus.co", "role": "customer"}


def test_token_sin_tipo_o_sin_vencimiento_no_abre_la_cuenta(client, register):
    import jwt
    from datetime import datetime, timedelta, timezone
    from app.core.config import settings
    email = register()["email"]
    for campo in ("type", "exp"):
        claims = {"sub": email, "type": "access", "exp": datetime.now(timezone.utc) + timedelta(minutes=30)}
        del claims[campo]
        sin = jwt.encode(claims, settings.JWT_SECRET, algorithm="HS256")
        assert client.get("/api/v1/auth/me", headers=bearer(sin)).status_code == 401, campo


def test_no_arranca_con_un_secreto_corto(monkeypatch):
    import pytest
    from pydantic import ValidationError
    from app.core.config import Settings
    monkeypatch.setenv("JWT_SECRET", "corto")
    with pytest.raises(ValidationError):
        Settings()


def test_cors_no_entrega_credenciales_a_cualquier_sitio(client):
    r = client.get("/health", headers={"Origin": "https://sitio-ajeno.example"})
    assert r.headers.get("access-control-allow-origin") == "*"
    assert "access-control-allow-credentials" not in r.headers
