"""Pruebas obligatorias de integridad, identidad y concurrencia (LOTERIA-DB-HOTFIX-01)."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import inspect, text

from app import create_app
from app.cli import migrar_esquema
from app.db import db
from app.models import Board, Card, Game, User, Winner
from tests.conftest import TestConfig

pytestmark = pytest.mark.usefixtures("limpia_bd")

PASS = "clave-segura-123"


def _reg(cli, username, role="jugador"):
    r = cli.post(
        "/api/auth/register",
        json={"username": username, "password": PASS, "role": role},
    )
    assert r.status_code == 201, r.get_json()
    return r.get_json()["user"]


def test_01_02_registro_nuevo_y_duplicado_normalizado(app):
    c1 = app.test_client()
    u = _reg(c1, "  Pedro   Izquierdo  ", role="profesor")
    assert u["username"] == "Pedro Izquierdo"

    c2 = app.test_client()
    r_dup = c2.post(
        "/api/auth/register",
        json={"username": "pedro izquierdo", "password": PASS, "role": "profesor"},
    )
    assert r_dup.status_code == 409


def test_03_04_invitado_y_registro_no_bloquean_nombres(app):
    profe = app.test_client()
    _reg(profe, "ProfeUno", role="profesor")
    g1 = profe.post("/api/games", json={"figure": "fila", "mode": "manual"}).get_json()["code"]
    g2 = profe.post("/api/games", json={"figure": "fila", "mode": "manual"}).get_json()["code"]

    # 3. Dos invitados en salas distintas usan el mismo nombre "Carlos"
    inv1 = app.test_client()
    inv2 = app.test_client()
    assert inv1.post("/salas/unirse", data={"code": g1, "username": "Carlos"}).status_code == 302
    assert inv2.post("/salas/unirse", data={"code": g2, "username": "Carlos"}).status_code == 302

    # 4. Una cuenta real puede registrarse con "Carlos" sin ser bloqueada por invitados
    cuenta = app.test_client()
    reg = _reg(cuenta, "Carlos", role="jugador")
    assert reg["username"] == "Carlos"


def test_05_intento_suplantacion_cuenta_registrada(app):
    profe = app.test_client()
    _reg(profe, "ProfeReal", role="profesor")
    alumno = app.test_client()
    _reg(alumno, "Maria Perez", role="jugador")

    code = profe.post("/api/games", json={"figure": "fila", "mode": "manual"}).get_json()["code"]

    impostor = app.test_client()
    r = impostor.post("/salas/unirse", data={"code": code, "username": "  maria   perez "})
    assert r.status_code == 401


def test_06_07_08_autorizacion_creacion_y_control_de_salas(app):
    # 6. Profesor sin sesión no puede crear sala (web ni API)
    anon = app.test_client()
    assert anon.get("/salas/crear").status_code == 302
    assert anon.post("/salas/crear", data={"figure": "fila"}).status_code == 401
    assert anon.post("/api/games", json={"figure": "fila"}).status_code == 401

    # 8. Jugador autenticado no puede crear ni controlar sala
    jugador = app.test_client()
    _reg(jugador, "AlumnoAuth", role="jugador")
    assert jugador.post("/salas/crear", data={"figure": "fila"}).status_code == 403
    assert jugador.post("/api/games", json={"figure": "fila"}).status_code == 403

    # 7. Profesor autenticado crea sala por web e inicia por panel
    profe = app.test_client()
    _reg(profe, "ProfeAuth", role="profesor")
    r_crear = profe.post("/salas/crear", data={"figure": "fila", "mode": "manual"})
    assert r_crear.status_code == 302
    code = r_crear.headers["Location"].rstrip("/").split("/")[-1]
    assert jugador.post(f"/panel/{code}/iniciar").status_code == 403
    assert profe.post(f"/panel/{code}/iniciar", headers={"Accept": "application/json"}).status_code == 200


def test_09_10_11_12_invitados_homonimos_reconexion_y_apropiacion(app):
    profe = app.test_client()
    _reg(profe, "ProfeSalas", role="profesor")
    c1 = profe.post("/api/games", json={"figure": "fila", "mode": "manual"}).get_json()["code"]
    c2 = profe.post("/api/games", json={"figure": "fila", "mode": "manual"}).get_json()["code"]

    # 9. Invitados homónimos en salas distintas -> User.id distintos
    a1 = app.test_client()
    a2 = app.test_client()
    assert a1.post("/salas/unirse", data={"code": c1, "username": "Sofía"}).status_code == 302
    assert a2.post("/salas/unirse", data={"code": c2, "username": "Sofía"}).status_code == 302

    with app.app_context():
        sofias = db.session.query(User).filter_by(display_name="Sofía", is_guest=True).all()
        assert len(sofias) == 2
        assert sofias[0].id != sofias[1].id

    # 10. Invitado homónimo en la misma sala -> 409
    intruso = app.test_client()
    assert intruso.post("/salas/unirse", data={"code": c1, "username": "sofía"}).status_code == 409

    # 11. Reconexión legítima desde el mismo navegador recupera su tablero
    r_re = a1.post("/salas/unirse", data={"code": c1, "username": "Sofía"})
    assert r_re.status_code == 302
    assert a1.get(f"/salas/{c1}/jugador").status_code == 200

    # 12. Otro navegador no puede apropiarse del tablero ni reclamar
    assert intruso.get(f"/salas/{c1}/jugador").status_code == 302
    assert intruso.post(f"/api/games/{c1}/claim", json={"marcadas": [1, 2, 3, 4]}).status_code == 401


def test_13_14_reinicio_servidor_y_cookies_antiguas_tras_limpieza(app):
    # 13. Reinicio de app (nueva instancia create_app) conserva datos
    profe = app.test_client()
    _reg(profe, "ProfePersiste", role="profesor")
    code = profe.post("/api/games", json={"figure": "fila", "mode": "manual"}).get_json()["code"]
    inv = app.test_client()
    assert inv.post("/salas/unirse", data={"code": code, "username": "InvPersiste"}).status_code == 302

    class _RestartedConfig(TestConfig):
        SQLALCHEMY_DATABASE_URI = app.config["SQLALCHEMY_DATABASE_URI"]

    app_restarted = create_app(_RestartedConfig)
    with app_restarted.app_context():
        assert db.session.query(Game).filter_by(code=code).one().host.username == "ProfePersiste"

    # 14. Cookies antiguas tras limpieza local (reutilización de IDs) son rechazadas
    with app.app_context():
        old_prof_id = db.session.query(User).filter_by(username="ProfePersiste").one().id
        old_board_id = db.session.query(Board).one().id
        db.session.execute(text("TRUNCATE users, games, boards, board_cards, called_cards, winners RESTART IDENTITY CASCADE"))
        db.session.commit()

    # Se crean nuevos registros que reutilizan exactamente los mismos IDs (1, 1)
    nuevo_profe = app.test_client()
    u_nuevo = _reg(nuevo_profe, "OtroProfe", role="profesor")
    assert u_nuevo["id"] == old_prof_id
    c_nuevo = nuevo_profe.post("/api/games", json={"figure": "fila", "mode": "manual"}).get_json()["code"]
    nuevo_inv = app.test_client()
    assert nuevo_inv.post("/salas/unirse", data={"code": c_nuevo, "username": "OtroInv"}).status_code == 302
    with app.app_context():
        assert db.session.query(Board).one().id == old_board_id

    # Las cookies antiguas NO deben dar acceso a los nuevos registros
    assert profe.get("/api/auth/me").status_code == 401
    assert inv.get(f"/salas/{c_nuevo}/jugador").status_code == 302


def test_15_16_concurrencia_usuarios_tableros_y_reclamos(app):
    profe = app.test_client()
    _reg(profe, "ProfeConc", role="profesor")
    code = profe.post("/api/games", json={"figure": "tablero_lleno", "mode": "manual"}).get_json()["code"]

    # 15. Creación concurrente de 8 usuarios y sus tableros
    def join_worker(idx):
        cli = app.test_client()
        r_reg = cli.post(
            "/api/auth/register",
            json={"username": f"conc_u_{idx}", "password": PASS, "role": "jugador"},
        )
        assert r_reg.status_code == 201
        r_join = cli.post(f"/api/games/{code}/join")
        assert r_join.status_code == 201
        return cli, r_join.get_json()["cards"]

    with ThreadPoolExecutor(max_workers=4) as pool:
        jugadores = list(pool.map(join_worker, range(8)))

    with app.app_context():
        assert db.session.query(Board).count() == 8

    # Iniciar y cantar las 54 cartas para que todos tengan tablero_lleno válido
    assert profe.post(f"/api/games/{code}/start").status_code == 200
    for _ in range(54):
        assert profe.post(f"/api/games/{code}/next-card").status_code == 200

    # 16. Reclamos simultáneos de victoria -> exactamente 1 ganador en BD
    def claim_worker(item):
        cli, cards = item
        return cli.post(f"/api/games/{code}/claim", json={"marcadas": [c["id"] for c in cards]}).status_code

    with ThreadPoolExecutor(max_workers=4) as pool:
        statuses = list(pool.map(claim_worker, jugadores))

    assert statuses.count(200) == 1
    assert all(s in (200, 409) for s in statuses)
    with app.app_context():
        assert db.session.query(Winner).count() == 1


def test_17_20_partida_completa_e_integridad_ranking(app):
    profe = app.test_client()
    _reg(profe, "ProfeFull", role="profesor")
    c1 = profe.post("/api/games", json={"figure": "tablero_lleno", "mode": "manual"}).get_json()["code"]
    c2 = profe.post("/api/games", json={"figure": "tablero_lleno", "mode": "manual"}).get_json()["code"]

    # Invitado "Luis" gana en c1 y otro invitado "Luis" gana en c2
    inv1 = app.test_client()
    inv2 = app.test_client()
    assert inv1.post("/salas/unirse", data={"code": c1, "username": "Luis"}).status_code == 302
    assert inv2.post("/salas/unirse", data={"code": c2, "username": "Luis"}).status_code == 302

    for code, inv_cli in ((c1, inv1), (c2, inv2)):
        assert profe.post(f"/panel/{code}/iniciar", headers={"Accept": "application/json"}).status_code == 200
        for _ in range(54):
            assert profe.post(f"/panel/{code}/siguiente-carta", headers={"Accept": "application/json"}).status_code == 200
        with app.app_context():
            b = (
                db.session.query(Board)
                .join(Game, Board.game_id == Game.id)
                .filter(Game.code == code)
                .one()
            )
            ids = [bc.card_id for bc in b.cards]
        r_claim = inv_cli.post(f"/api/games/{code}/claim", json={"marcadas": ids})
        assert r_claim.status_code == 200 and r_claim.get_json()["valid"] is True

    # 17. Ranking mantiene 2 entradas separadas (1 win cada una), nunca 2 wins fusionados
    ranking = app.test_client().get("/api/ranking").get_json()["ranking"]
    luises = [r for r in ranking if r["username"] == "Luis"]
    assert len(luises) == 2
    assert all(r["wins"] == 1 for r in luises)


def test_18_19_migracion_esquema_e_init_seed_idempotentes(app):
    # 19. init-db y seed-cards idempotentes con 54 cartas
    runner = app.test_cli_runner()
    with app.app_context():
        r1 = runner.invoke(args=["init-db"])
        r2 = runner.invoke(args=["seed-cards"])
        r3 = runner.invoke(args=["seed-cards"])
        assert r1.exit_code == 0
        assert r2.exit_code == 0
        assert r3.exit_code == 0
        assert db.session.query(Card).count() == 54

    # 18. Simula tabla legacy sin nuevas columnas y verifica migrate-db idempotente
    with app.app_context():
        db.session.execute(text("ALTER TABLE users DROP COLUMN IF EXISTS session_token"))
        db.session.execute(text("ALTER TABLE users DROP COLUMN IF EXISTS is_guest"))
        db.session.execute(text("ALTER TABLE users DROP COLUMN IF EXISTS display_name"))
        db.session.commit()

        migradas = migrar_esquema()
        assert "users.display_name" in migradas
        assert "users.is_guest" in migradas
        assert "users.session_token" in migradas

        cols = {c["name"] for c in inspect(db.engine).get_columns("users")}
        assert {"display_name", "is_guest", "session_token"} <= cols
        assert migrar_esquema() == []
