#!/usr/bin/env python3
"""Prueba de humo del frontend contra una app ya levantada (SCRUM-21).

Uso:  python3 scripts/smoke_frontend.py [URL_BASE]     (por defecto http://127.0.0.1:5000)

Requiere la base con las tablas y las 54 cartas (`flask init-db` y
`flask seed-cards`). Solo usa la biblioteca estándar, así que corre en las
GitHub Actions sin instalar nada.

Recorre el flujo web de un salón de clase y sale con código 1 al primer fallo:
  1. los estáticos del frontend (CSS, JS y las 54 imágenes) se sirven bien;
  2. el profesor (con cuenta) crea la sala por el formulario web;
  3. un alumno con cuenta y un INVITADO (solo con su nombre, por /salas/unirse)
     reciben su tablero; la página trae las 16 casillas, el botón ¡Lotería! y sus scripts;
  4. la pantalla del profe carga y /state se puede leer sin sesión;
  5. una carta cantada tiene imagen; los "¡Lotería!" falsos se rechazan;
  6. sin sesión el reclamo da 401, y con todo el mazo cantado el INVITADO gana
     con la fila y /state lo confirma (lo que dispara la animación).
"""

import http.cookiejar
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid

CLAVE = "clave-de-humo-123"
TOTAL_CARTAS = 54
TIEMPO_LIMITE = 15  # segundos por petición: una app colgada no cuelga el pipeline


class Fallo(Exception):
    pass


def comprobar(condicion, mensaje):
    if not condicion:
        raise Fallo(mensaje)


class Cliente:
    """Navegador mínimo con su propia sesión (cookies)."""

    def __init__(self, base):
        self.base = base.rstrip("/")
        self.ultima_url = ""
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )

    def pedir(self, metodo, ruta, cuerpo=None, formulario=None):
        """Devuelve (status, cabeceras, bytes); no lanza por 4xx/5xx.

        Sigue las redirecciones como un navegador y deja la URL final en
        `ultima_url`. `formulario` envía un form web (application/x-www-form-urlencoded).
        """
        datos = None
        cabeceras = {"Accept": "application/json, text/html"}
        if cuerpo is not None:
            datos = json.dumps(cuerpo).encode("utf-8")
            cabeceras["Content-Type"] = "application/json"
        elif formulario is not None:
            datos = urllib.parse.urlencode(formulario).encode("utf-8")
            cabeceras["Content-Type"] = "application/x-www-form-urlencoded"
        peticion = urllib.request.Request(
            self.base + ruta, data=datos, method=metodo, headers=cabeceras
        )
        try:
            resp = self.opener.open(peticion, timeout=TIEMPO_LIMITE)
        except urllib.error.HTTPError as err:
            resp = err
        self.ultima_url = resp.geturl()
        return resp.code, resp.headers, resp.read()

    def json(self, metodo, ruta, cuerpo=None):
        status, _, crudo = self.pedir(metodo, ruta, cuerpo)
        try:
            return status, json.loads(crudo.decode("utf-8"))
        except ValueError:
            raise Fallo(f"{metodo} {ruta} no devolvió JSON (status {status})")

    def html(self, ruta, metodo="GET", formulario=None):
        status, _, crudo = self.pedir(metodo, ruta, formulario=formulario)
        return status, crudo.decode("utf-8", errors="replace")


def paso(texto):
    print(f"  ✔ {texto}", flush=True)


def ids_de_tablero(html):
    """Ids de las cartas de la página del alumno, en el orden en que se ven."""
    return [int(n) for n in re.findall(r'data-card-id="(\d+)"', html)]


def probar_estaticos(anonimo):
    rutas = [
        "/static/css/tablero.css",
        "/static/css/pantalla.css",
        "/static/css/inicio.css",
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


def comprobar_pagina_tablero(anonimo, html, etiqueta):
    comprobar(len(ids_de_tablero(html)) == 16, f"{etiqueta}: la página no muestra 16 cartas")
    for marca in ("data-loteria", "data-claim-url", "js/jugador.js", "js/comun.js", "css/tablero.css"):
        comprobar(marca in html, f"{etiqueta}: la página del tablero no incluye {marca!r}")
    for ruta in set(re.findall(r'src="(/static/images/cartas/\d+\.webp)"', html)):
        status, _, _ = anonimo.pedir("GET", ruta)
        comprobar(status == 200, f"{etiqueta}: imagen {ruta} respondió {status}")


def main(base):
    sufijo = uuid.uuid4().hex[:8]
    anonimo, profe, alumno, invitado = (Cliente(base) for _ in range(4))
    nombre_profe = f"profe_{sufijo}"
    nombre_alumno = f"alumno_{sufijo}"
    nombre_invitado = f"Invitado {sufijo}"

    status, datos = anonimo.json("GET", "/health")
    comprobar(status == 200 and datos.get("database") == "ok", f"/health: {status} {datos}")
    paso("la app y la base responden en /health")

    probar_estaticos(anonimo)

    status, html = anonimo.html("/")
    comprobar(status == 200 and "¡Juguemos Lotería!" in html, f"la página principal no carga bien: {status}")
    for enlace in ("/salas/unirse", "/salas/crear", "/panel/", "/ranking", "/auth/login", "/auth/registro", "css/inicio.css"):
        comprobar(enlace in html, f"la página principal no enlaza a {enlace!r}")
    paso("la página principal carga con sus accesos de alumno, profesor, ranking y cómo jugar")

    # --- El profesor crea la sala por el formulario web ---
    registrar(profe, nombre_profe, "profesor")
    status, html = profe.html(
        "/salas/crear",
        metodo="POST",
        formulario={"username": nombre_profe, "figure": "fila", "mode": "manual"},
    )
    coincidencia = re.fullmatch(r".*/salas/([A-Z0-9]+)", profe.ultima_url)
    comprobar(status == 200 and coincidencia, f"crear sala por web: {status} {profe.ultima_url}")
    codigo = coincidencia.group(1)
    comprobar(f"/pantalla/{codigo}" in html, "la sala del profe no enlaza a la pantalla grande")
    paso(f"el profesor creó la sala {codigo} por el formulario web")

    # --- Un alumno con cuenta y un invitado reciben su tablero ---
    registrar(alumno, nombre_alumno, "jugador")
    status, tablero = alumno.json("POST", f"/api/games/{codigo}/join")
    comprobar(status == 201, f"unirse con cuenta: {status} {tablero}")

    status, html_invitado = invitado.html(
        "/salas/unirse", metodo="POST", formulario={"code": codigo, "username": nombre_invitado}
    )
    comprobar(
        status == 200 and invitado.ultima_url.endswith(f"/salas/{codigo}/jugador"),
        f"el invitado no llegó a su tablero: {status} {invitado.ultima_url}",
    )
    comprobar_pagina_tablero(anonimo, html_invitado, "invitado")
    ids_invitado = ids_de_tablero(html_invitado)
    id_tablero_invitado = re.search(r'data-board-id="(\d+)"', html_invitado)
    comprobar(id_tablero_invitado is not None, "la página del invitado no trae data-board-id")

    status, html_alumno = alumno.html(f"/salas/{codigo}/jugador")
    comprobar(status == 200, f"/salas/{codigo}/jugador (con cuenta) respondió {status}")
    comprobar_pagina_tablero(anonimo, html_alumno, "alumno con cuenta")
    paso("alumno con cuenta e invitado: 16 casillas con imagen, botón ¡Lotería! y scripts")

    # --- Pantalla grande del profe ---
    status, html = anonimo.html(f"/pantalla/{codigo}")
    comprobar(status == 200, f"/pantalla/{codigo} respondió {status}")
    for marca in ("data-pantalla", f'data-game-code="{codigo}"', "js/pantalla.js", "css/pantalla.css"):
        comprobar(marca in html, f"la pantalla del profe no incluye {marca!r}")
    status, _ = anonimo.html("/pantalla/ZZZZZZ")
    comprobar(status == 404, f"/pantalla con un código inexistente debía dar 404, dio {status}")
    status, estado = anonimo.json("GET", f"/api/games/{codigo}/state")
    comprobar(
        status == 200 and estado["status"] == "espera" and estado["players"] == 2,
        f"/state sin sesión: {status} {estado}",
    )
    status, sala = anonimo.json("GET", f"/salas/{codigo}/estado")
    comprobar(
        status == 200 and {nombre_alumno, nombre_invitado} <= set(sala["players"]),
        f"la sala de espera no lista a los dos alumnos: {sala}",
    )
    paso("la pantalla del profe carga, /state se lee sin sesión y lista a los 2 alumnos")

    # --- Juego: carta cantada y reclamos falsos ---
    status, datos = profe.json("POST", f"/api/games/{codigo}/start")
    comprobar(status == 200 and datos["status"] == "en_juego", f"iniciar: {status} {datos}")

    status, datos = profe.json("POST", f"/api/games/{codigo}/next-card")
    comprobar(status == 200, f"next-card: {status} {datos}")
    status, estado = anonimo.json("GET", f"/api/games/{codigo}/state")
    actual = estado["current_card"]
    comprobar(actual and actual["id"] == datos["card"]["id"], "/state no muestra la carta cantada")
    status, _, _ = anonimo.pedir("GET", f"/static/images/cartas/{actual['id']}.webp")
    comprobar(status == 200, "la carta cantada no tiene imagen para la pantalla grande")

    status, datos = anonimo.json("POST", f"/api/games/{codigo}/claim", {"marcadas": []})
    comprobar(status == 401, f"sin sesión el reclamo debía dar 401, dio {status} {datos}")
    for cliente, etiqueta in ((alumno, "con cuenta"), (invitado, "invitado")):
        status, datos = cliente.json("POST", f"/api/games/{codigo}/claim", {"marcadas": []})
        comprobar(
            status == 200 and datos.get("valid") is False,
            f"un ¡Lotería! falso ({etiqueta}) debía rechazarse: {status} {datos}",
        )
    status, estado = anonimo.json("GET", f"/api/games/{codigo}/state")
    comprobar(
        estado["winner"] is None and estado["status"] == "en_juego",
        "un reclamo falso terminó la partida",
    )
    paso("sin sesión da 401; los ¡Lotería! falsos (cuenta e invitado) se rechazan y la partida sigue")

    # --- Victoria real del invitado ---
    for _ in range(TOTAL_CARTAS - 1):
        status, datos = profe.json("POST", f"/api/games/{codigo}/next-card")
        comprobar(status == 200, f"next-card: {status} {datos}")
    primera_fila = ids_invitado[:4]
    status, datos = invitado.json("POST", f"/api/games/{codigo}/claim", {"marcadas": primera_fila})
    comprobar(
        status == 200 and datos.get("valid") is True,
        f"la primera fila del invitado con todo el mazo cantado debía ganar: {status} {datos}",
    )
    status, estado = anonimo.json("GET", f"/api/games/{codigo}/state")
    ganador = estado["winner"]
    comprobar(
        estado["status"] == "terminada"
        and ganador
        and ganador["username"] == nombre_invitado
        and str(ganador["board_id"]) == id_tablero_invitado.group(1)
        and ganador["figure"] == "fila",
        f"/state no confirma al ganador invitado: {estado}",
    )
    status, datos = alumno.json("POST", f"/api/games/{codigo}/claim", {"marcadas": []})
    comprobar(status == 409, f"un reclamo con la partida terminada debía dar 409, dio {status}")
    paso("el invitado gana con ¡Lotería! y /state trae el ganador que dispara la animación")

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