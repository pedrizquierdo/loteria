#!/usr/bin/env python3
"""Prueba de humo del frontend contra una app ya levantada

Uso:  python3 scripts/smoke_frontend.py [URL_BASE]     (por defecto http://127.0.0.1:5000)

Requiere la base con las tablas y las 54 cartas (`flask init-db` y
`flask seed-cards`). Solo usa la biblioteca estándar, así que corre en las
GitHub Actions sin instalar nada.

Recorre lo que ve un salón de clase y sale con código 1 al primer fallo:
  1. los estáticos del frontend (CSS, JS y las 54 imágenes) se sirven bien;
  2. un profesor crea la partida y un alumno se une y recibe su tablero;
  3. la página del tablero trae las 16 casillas, el botón ¡Lotería! y sus scripts;
  4. la pantalla del profe carga y /state se puede leer sin sesión;
  5. una carta cantada tiene imagen; un "¡Lotería!" falso es rechazado;
  6. con todo el mazo cantado, el "¡Lotería!" verdadero gana y /state lo confirma.
"""

import http.cookiejar
import json
import re
import sys
import urllib.error
import urllib.request
import uuid

CLAVE = "clave-de-humo-123"
TOTAL_CARTAS = 54


class Fallo(Exception):
    pass


def comprobar(condicion, mensaje):
    if not condicion:
        raise Fallo(mensaje)


class Cliente:
    """Navegador mínimo con su propia sesión (cookies)."""

    def __init__(self, base):
        self.base = base.rstrip("/")
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )

    def pedir(self, metodo, ruta, cuerpo=None):
        """Devuelve (status, cabeceras, bytes); no lanza por 4xx/5xx."""
        datos = None
        cabeceras = {"Accept": "application/json, text/html"}
        if cuerpo is not None:
            datos = json.dumps(cuerpo).encode("utf-8")
            cabeceras["Content-Type"] = "application/json"
        peticion = urllib.request.Request(
            self.base + ruta, data=datos, method=metodo, headers=cabeceras
        )
        try:
            resp = self.opener.open(peticion, timeout=15)
        except urllib.error.HTTPError as err:
            resp = err
        return resp.code, resp.headers, resp.read()

    def json(self, metodo, ruta, cuerpo=None):
        status, _, crudo = self.pedir(metodo, ruta, cuerpo)
        try:
            return status, json.loads(crudo.decode("utf-8"))
        except ValueError:
            raise Fallo(f"{metodo} {ruta} no devolvió JSON (status {status})")

    def html(self, ruta):
        status, _, crudo = self.pedir("GET", ruta)
        return status, crudo.decode("utf-8", errors="replace")


def paso(texto):
    print(f"  ✔ {texto}", flush=True)


def probar_estaticos(anonimo):
    rutas = [
        "/static/css/tablero.css",
        "/static/css/pantalla.css",
        "/static/js/comun.js",
        "/static/js/jugador.js",
        "/static/js/pantalla.js",
    ]
    for ruta in rutas:
        status, _, crudo = anonimo.pedir("GET", ruta)
        comprobar(status == 200 and len(crudo) > 500, f"{ruta} no se sirve (status {status})")
    for numero in range(1, TOTAL_CARTAS + 1):
        ruta = f"/static/images/cartas/{numero}.webp"
        status, cabeceras, crudo = anonimo.pedir("GET", ruta)
        comprobar(status == 200, f"{ruta} respondió {status}")
        comprobar(
            cabeceras.get_content_type() == "image/webp" and len(crudo) > 1000,
            f"{ruta} no es una imagen webp válida",
        )
    paso(f"estáticos del frontend: {len(rutas)} archivos y {TOTAL_CARTAS} cartas")


def registrar(cliente, nombre, rol):
    status, datos = cliente.json(
        "POST",
        "/api/auth/register",
        {"username": nombre, "password": CLAVE, "role": rol},
    )
    comprobar(status == 201, f"registro de {nombre} falló: {status} {datos}")


def main(base):
    sufijo = uuid.uuid4().hex[:8]
    anonimo, profe, alumno = Cliente(base), Cliente(base), Cliente(base)

    status, datos = anonimo.json("GET", "/health")
    comprobar(status == 200 and datos.get("database") == "ok", f"/health: {status} {datos}")
    paso("la app y la base responden en /health")

    probar_estaticos(anonimo)

    nombre_alumno = f"alumno_{sufijo}"
    registrar(profe, f"profe_{sufijo}", "profesor")
    registrar(alumno, nombre_alumno, "jugador")

    status, juego = profe.json("POST", "/api/games", {"figure": "fila", "mode": "manual"})
    comprobar(status == 201, f"crear partida: {status} {juego}")
    codigo = juego["code"]

    status, tablero = alumno.json("POST", f"/api/games/{codigo}/join")
    comprobar(status == 201, f"unirse: {status} {tablero}")
    cartas = sorted(tablero["cards"], key=lambda c: c["position"])
    comprobar(
        [c["position"] for c in cartas] == list(range(16)), "el tablero no trae 16 posiciones"
    )
    paso(f"partida {codigo}: el alumno recibió su tablero de 16 cartas")

    # --- Tablero en el celular ---
    status, html = alumno.html(f"/salas/{codigo}/jugador")
    comprobar(status == 200, f"/salas/{codigo}/jugador respondió {status}")
    ids_html = re.findall(r'data-card-id="(\d+)"', html)
    comprobar(
        sorted(map(int, ids_html)) == sorted(c["id"] for c in cartas),
        "la página del tablero no muestra las 16 cartas del alumno",
    )
    for marca in ("data-loteria", "data-claim-url", "js/jugador.js", "js/comun.js", "css/tablero.css"):
        comprobar(marca in html, f"la página del tablero no incluye {marca!r}")
    for ruta in set(re.findall(r'src="(/static/images/cartas/\d+\.webp)"', html)):
        status, _, _ = anonimo.pedir("GET", ruta)
        comprobar(status == 200, f"imagen del tablero {ruta} respondió {status}")
    paso("la página del tablero trae 16 casillas con imagen, el botón ¡Lotería! y sus scripts")

    # --- Pantalla grande del profe ---
    status, html = anonimo.html(f"/pantalla/{codigo}")
    comprobar(status == 200, f"/pantalla/{codigo} respondió {status}")
    for marca in ("data-pantalla", f'data-game-code="{codigo}"', "js/pantalla.js", "css/pantalla.css"):
        comprobar(marca in html, f"la pantalla del profe no incluye {marca!r}")
    status, _ = anonimo.html("/pantalla/ZZZZZZ")
    comprobar(status == 404, f"/pantalla con un código inexistente debía dar 404, dio {status}")
    status, estado = anonimo.json("GET", f"/api/games/{codigo}/state")
    comprobar(
        status == 200 and estado["status"] == "espera" and estado["players"] == 1,
        f"/state sin sesión: {status} {estado}",
    )
    paso("la pantalla del profe carga y /state se lee sin sesión")

    # --- Juego: carta cantada y reclamo falso ---
    status, datos = profe.json("POST", f"/api/games/{codigo}/start")
    comprobar(status == 200 and datos["status"] == "en_juego", f"iniciar: {status} {datos}")

    status, datos = profe.json("POST", f"/api/games/{codigo}/next-card")
    comprobar(status == 200, f"next-card: {status} {datos}")
    status, estado = anonimo.json("GET", f"/api/games/{codigo}/state")
    actual = estado["current_card"]
    comprobar(actual and actual["id"] == datos["card"]["id"], "/state no muestra la carta cantada")
    status, _, _ = anonimo.pedir("GET", f"/static/images/cartas/{actual['id']}.webp")
    comprobar(status == 200, "la carta cantada no tiene imagen para la pantalla grande")

    status, datos = alumno.json("POST", f"/api/games/{codigo}/claim", {"marcadas": []})
    comprobar(
        status == 200 and datos.get("valid") is False,
        f"un ¡Lotería! sin figura debía rechazarse: {status} {datos}",
    )
    status, estado = anonimo.json("GET", f"/api/games/{codigo}/state")
    comprobar(estado["winner"] is None and estado["status"] == "en_juego", "el reclamo falso terminó la partida")
    paso("el ¡Lotería! falso se rechaza y la partida sigue")

    # --- Victoria real ---
    for _ in range(TOTAL_CARTAS - 1):
        status, datos = profe.json("POST", f"/api/games/{codigo}/next-card")
        comprobar(status == 200, f"next-card: {status} {datos}")
    primera_fila = [c["id"] for c in cartas[:4]]
    status, datos = alumno.json("POST", f"/api/games/{codigo}/claim", {"marcadas": primera_fila})
    comprobar(
        status == 200 and datos.get("valid") is True,
        f"la primera fila con todo el mazo cantado debía ganar: {status} {datos}",
    )
    status, estado = anonimo.json("GET", f"/api/games/{codigo}/state")
    ganador = estado["winner"]
    comprobar(
        estado["status"] == "terminada"
        and ganador
        and ganador["username"] == nombre_alumno
        and ganador["board_id"] == tablero["board_id"]
        and ganador["figure"] == "fila",
        f"/state no confirma al ganador: {estado}",
    )
    status, datos = alumno.json("POST", f"/api/games/{codigo}/claim", {"marcadas": primera_fila})
    comprobar(status == 409, f"un segundo reclamo debía dar 409, dio {status}")
    paso("el ¡Lotería! verdadero gana y /state trae el ganador que dispara la animación")

    print("\nPrueba de humo del frontend: OK")


if __name__ == "__main__":
    url = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:5000"
    print(f"Prueba de humo del frontend contra {url}")
    try:
        main(url)
    except Fallo as error:
        print(f"\n  ✘ {error}\n\nPrueba de humo del frontend: FALLÓ", file=sys.stderr)
        sys.exit(1)
    except (urllib.error.URLError, OSError) as error:
        print(f"\n  ✘ No se pudo conectar con {url}: {error}", file=sys.stderr)
        sys.exit(1)