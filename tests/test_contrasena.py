"""Cambio y restablecimiento de la contraseña."""
from tests.conftest import PASSWORD, bearer, outbox

NUEVA = "Nueva-clave2"


def test_cambio_pide_la_contrasena_actual(client, register, login):
    register()
    token = login().json()["access_token"]
    r = client.put("/api/v1/auth/password", headers=bearer(token),
                   json={"current_password": "otra", "new_password": NUEVA})
    assert r.status_code == 400
    r = client.put("/api/v1/auth/password", headers=bearer(token),
                   json={"current_password": PASSWORD, "new_password": NUEVA})
    assert r.status_code == 200  # con la sesión nueva (ver la prueba de las demás sesiones)
    assert login().status_code == 401
    assert login(password=NUEVA).status_code == 200


def test_pedir_el_correo_responde_igual_exista_o_no_la_cuenta(client, db, register):
    register()
    nadie = client.post("/api/v1/auth/password-reset/request", json={"email": "nadie@cinemaplus.co"})
    ana = client.post("/api/v1/auth/password-reset/request", json={"email": "ana@cinemaplus.co"})
    assert nadie.status_code == ana.status_code == 202
    assert nadie.json() == ana.json()
    assert [e["user_email"] for e in outbox(db, "auth.password_reset_requested")] == ["ana@cinemaplus.co"]


def _token_del_correo(client, db):
    client.post("/api/v1/auth/password-reset/request", json={"email": "ana@cinemaplus.co"})
    return outbox(db, "auth.password_reset_requested")[-1]["reset_token"]


def test_el_enlace_cambia_la_contrasena_una_sola_vez(client, db, register, login):
    register()
    token = _token_del_correo(client, db)
    confirmar = {"token": token, "new_password": NUEVA}
    assert client.post("/api/v1/auth/password-reset/confirm", json=confirmar).status_code == 200
    assert login(password=NUEVA).status_code == 200
    assert client.post("/api/v1/auth/password-reset/confirm", json=confirmar).status_code == 400


def test_el_enlace_exige_contrasena_fuerte(client, db, register):
    register()
    token = _token_del_correo(client, db)
    r = client.post("/api/v1/auth/password-reset/confirm", json={"token": token, "new_password": "sinnumeros"})
    assert r.status_code == 400
    assert "mayúscula" in r.json()["detail"] and "número" in r.json()["detail"]


def test_enlace_inventado(client, register):
    register()
    r = client.post("/api/v1/auth/password-reset/confirm", json={"token": "inventado", "new_password": NUEVA})
    assert r.status_code == 400


def test_cambiar_la_contrasena_desbloquea_la_cuenta(client, db, register, login):
    register()
    for _ in range(5):
        login(password="otra")
    assert login().status_code == 429
    client.post("/api/v1/auth/password-reset/confirm", json={"token": _token_del_correo(client, db), "new_password": NUEVA})
    assert login(password=NUEVA).status_code == 200


def test_restablecer_la_contrasena_cierra_las_sesiones_abiertas(client, db, register, login):
    """Quien cambia la contraseña porque alguien entró a su cuenta lo deja fuera: ni su access ni su refresh sirven."""
    register()
    robada = login().json()
    assert client.get("/api/v1/auth/me", headers=bearer(robada["access_token"])).status_code == 200
    confirmar = {"token": _token_del_correo(client, db), "new_password": NUEVA}
    assert client.post("/api/v1/auth/password-reset/confirm", json=confirmar).status_code == 200
    assert client.get("/api/v1/auth/me", headers=bearer(robada["access_token"])).status_code == 401
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": robada["refresh_token"]}).status_code == 401
    assert login(password=NUEVA).status_code == 200  # la sesión nueva sí entra


def test_el_enlace_se_lee_y_se_borra_en_un_solo_paso(register):
    """Dos peticiones a la vez con el mismo enlace: solo una obtiene el correo (GETDEL)."""
    from app.core import redis_client
    register()
    redis_client.store_password_reset_token("ana@cinemaplus.co", "hash-de-prueba")
    assert redis_client.consume_password_reset_token("hash-de-prueba") == "ana@cinemaplus.co"
    assert redis_client.consume_password_reset_token("hash-de-prueba") is None


def test_una_contrasena_debil_no_gasta_el_enlace(client, db, register, login):
    register()
    token = _token_del_correo(client, db)
    assert client.post("/api/v1/auth/password-reset/confirm", json={"token": token, "new_password": "sin-mayuscula1"}).status_code == 400
    assert client.post("/api/v1/auth/password-reset/confirm", json={"token": token, "new_password": NUEVA}).status_code == 200


def test_el_log_del_restablecimiento_no_lleva_el_correo(client, db, register, caplog):
    register()
    token = _token_del_correo(client, db)
    caplog.clear()
    with caplog.at_level("INFO"):
        client.post("/api/v1/auth/password-reset/confirm", json={"token": token, "new_password": NUEVA})
    assert "Password reset confirmed for user_id=" in caplog.text
    assert "ana@cinemaplus.co" not in caplog.text


def test_registrarse_e_iniciar_sesion_no_dejan_el_correo_en_el_log(register, login, caplog):
    with caplog.at_level("INFO", logger="app"):
        register()
        login()
    assert "user_id=" in caplog.text and "ana@cinemaplus.co" not in caplog.text


def test_cambiar_la_contrasena_cierra_las_demas_sesiones_y_entrega_una_nueva(client, register, login):
    """La de otro dispositivo (quizá de un intruso) queda fuera; quien la cambió sigue adentro con los tokens nuevos."""
    register()
    otra = login(ip="10.0.0.2").json()
    esta = login().json()
    r = client.put("/api/v1/auth/password", headers=bearer(esta["access_token"]),
                   json={"current_password": PASSWORD, "new_password": NUEVA})
    assert r.status_code == 200
    nueva = r.json()
    assert nueva["token_type"] == "bearer" and nueva["access_token"] and nueva["refresh_token"]
    for vieja in (otra, esta):
        assert client.get("/api/v1/auth/me", headers=bearer(vieja["access_token"])).status_code == 401
        assert client.post("/api/v1/auth/refresh", json={"refresh_token": vieja["refresh_token"]}).status_code == 401
    assert client.get("/api/v1/auth/me", headers=bearer(nueva["access_token"])).status_code == 200
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": nueva["refresh_token"]}).status_code == 200


def test_dos_tokens_del_mismo_segundo_son_distintos():
    from app.core.security import create_access_token, decode_token
    a, b = create_access_token("ana@cinemaplus.co"), create_access_token("ana@cinemaplus.co")
    assert a != b and decode_token(a)["jti"] != decode_token(b)["jti"]
