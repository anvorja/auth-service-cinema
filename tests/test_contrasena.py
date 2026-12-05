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
    assert r.status_code == 204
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
