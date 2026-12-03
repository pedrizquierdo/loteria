"""¡Lotería! de un invitado: alumno que entra a la sala solo con su nombre.

`/salas/unirse` deja en la sesión `username` y `role` pero no `user_id`, así
que `POST /api/games/<code>/claim` debe aceptar esa identidad (y solo la de
usuarios de acceso rápido, sin contraseña real).
"""

import pytest

from sqlalchemy import func

from app.db import db
from app.models import Board, Game, User

pytestmark = pytest.mark.usefixtures("limpia_bd")

CLAVE = "clave-invitados-123"
INVITADO = "Invitada"


# ---------- utilidades ----------


def registrar(app, username, role):
    cli = app.test_client()
    resp = cli.post(
        "/api/auth/register",
        json={"username": username, "password": CLAVE, "role": role},
    )
    assert resp.status_code == 201, resp.get_json()
    return cli


def partida_iniciada(profe, figura="fila"):
    code = profe.post("/api/games", json={"figure": figura}).get_json()["code"]
    assert profe.post(f"/api/games/{code}/start").status_code == 200
    return code


def entrar_como_invitado(app, code, nombre=INVITADO):
    """Entra por el formulario web, igual que un alumno desde su celular."""
    cli = app.test_client()
    resp = cli.post("/salas/unirse", data={"code": code, "username": nombre})
    assert resp.status_code == 302, resp.get_data(as_text=True)
    return cli


def primera_fila(app, code, nombre=INVITADO):
    with app.app_context():
        tablero = (
            db.session.query(Board)
            .join(User, Board.user_id == User.id)
            .join(Game, Board.game_id == Game.id)
            .filter(
                Game.code == code,
                func.coalesce(User.display_name, User.username) == nombre,
            )
            .one()
        )
        return [c.card_id for c in tablero.cards[:4]]


def cantar_todo(profe, code):
    for _ in range(54):
        assert profe.post(f"/api/games/{code}/next-card").status_code == 200


def reclamar(cliente, code, marcadas):
    return cliente.post(f"/api/games/{code}/claim", json={"marcadas": marcadas})


# ---------- pruebas ----------


def test_invitado_gana_con_la_figura_completa(app):
    profe = registrar(app, "profe_invitados", "profesor")
    code = partida_iniciada(profe)
    invitado = entrar_como_invitado(app, code)
    fila = primera_fila(app, code)
    cantar_todo(profe, code)

    resp = reclamar(invitado, code, fila)

    assert resp.status_code == 200, resp.get_json()
    datos = resp.get_json()
    assert datos["valid"] is True
    assert datos["winner"]["username"] == INVITADO
    estado = invitado.get(f"/api/games/{code}/state").get_json()
    assert estado["status"] == "terminada"
    assert estado["winner"]["username"] == INVITADO


def test_invitado_con_reclamo_falso_sigue_jugando(app):
    profe = registrar(app, "profe_invitados", "profesor")
    code = partida_iniciada(profe)
    invitado = entrar_como_invitado(app, code)

    resp = reclamar(invitado, code, [])

    assert resp.status_code == 200
    assert resp.get_json() == {"valid": False}
    estado = invitado.get(f"/api/games/{code}/state").get_json()
    assert estado["status"] == "en_juego"
    assert estado["winner"] is None


def test_sin_sesion_el_reclamo_sigue_dando_401(app):
    profe = registrar(app, "profe_invitados", "profesor")
    code = partida_iniciada(profe)

    resp = reclamar(app.test_client(), code, [])

    assert resp.status_code == 401


def test_nombre_de_cuenta_registrada_no_se_acepta_como_invitado(app):
    profe = registrar(app, "profe_invitados", "profesor")
    registrar(app, "ana_registrada", "jugador")
    code = partida_iniciada(profe)

    suplantador = app.test_client()
    with suplantador.session_transaction() as sesion:
        sesion["username"] = "ana_registrada"
        sesion["role"] = "jugador"

    resp = reclamar(suplantador, code, [])

    assert resp.status_code == 401


def test_invitado_sin_tablero_en_la_partida_da_404(app):
    profe = registrar(app, "profe_invitados", "profesor")
    code_a = partida_iniciada(profe)
    code_b = partida_iniciada(profe)
    invitado = entrar_como_invitado(app, code_a)

    resp = reclamar(invitado, code_b, [])

    assert resp.status_code == 404

def test_otro_navegador_con_el_nombre_del_invitado_no_puede_reclamar(app):
    profe = registrar(app, "profe_invitados", "profesor")
    code = partida_iniciada(profe)
    invitada = entrar_como_invitado(app, code)
    cantar_todo(profe, code)
    fila = primera_fila(app, code)

    # Otro celular con la sesión de "Invitada" (sin haber obtenido el tablero).
    suplantador = app.test_client()
    with suplantador.session_transaction() as sesion:
        sesion["username"] = INVITADO
        sesion["role"] = "jugador"

    resp = reclamar(suplantador, code, fila)

    assert resp.status_code in (401, 404)
    estado = profe.get(f"/api/games/{code}/state").get_json()
    assert estado["status"] == "en_juego"
    assert estado["winner"] is None

    # La invitada real, desde su navegador, sí gana.
    resp_real = reclamar(invitada, code, fila)
    assert resp_real.status_code == 200
    assert resp_real.get_json()["valid"] is True


def test_invitado_no_reclama_con_el_tablero_de_un_homonimo_en_otra_sala(app):
    profe = registrar(app, "profe_invitados", "profesor")
    code_a = partida_iniciada(profe)
    code_b = partida_iniciada(profe)
    invitada_a = entrar_como_invitado(app, code_a)
    # Otra persona, en otro celular, usa el mismo nombre en la sala B.
    entrar_como_invitado(app, code_b)
    cantar_todo(profe, code_b)

    resp = reclamar(invitada_a, code_b, primera_fila(app, code_b))

    assert resp.status_code == 404
    assert profe.get(f"/api/games/{code_b}/state").get_json()["winner"] is None
