"""Lógica de salas: crear partida con código y unirse desde el celular.

Reutiliza los mismos modelos (`Game`, `Board`, `BoardCard`, `User`) y reglas
(`generar_tablero`) que la API `/api/games`, de modo que las salas creadas
desde la web y desde la API son completamente interoperables.

La identidad de invitado se comprueba con el acceso firmado a cada tablero.
"""

import secrets

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from app.auth import _SIN_PASSWORD, tablero_de_sesion
from app.db import db
from app.errors import ApiError
from app.game import DIFICULTADES, generar_tablero
from app.game.constantes import CARTAS
from app.models import (
    DIFICULTADES_VALIDAS,
    FIGURAS,
    MODOS,
    Board,
    BoardCard,
    CalledCard,
    Game,
    User,
)

# Sin 0/O ni 1/I/L para que el profesor pueda dictarlo y los alumnos teclearlo
# fácilmente desde el celular.
ALFABETO_CODIGO = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
LARGO_CODIGO = 6
MAX_LARGO_CODIGO = 12
MAX_LARGO_NOMBRE = 80
MAX_SEMILLA = 2**31
TOTAL_CARTAS = len(CARTAS)

ETIQUETAS_FIGURA = {
    "fila": "Fila",
    "columna": "Columna",
    "diagonal": "Diagonal",
    "cuatro_esquinas": "Cuatro esquinas",
    "tablero_lleno": "Tablero lleno",
}

DESCRIPCIONES_FIGURA = {
    "fila": "Completa cualquiera de las 4 líneas horizontales",
    "columna": "Completa cualquiera de las 4 líneas verticales",
    "diagonal": "Completa cualquiera de las 2 diagonales",
    "cuatro_esquinas": "Marca las 4 esquinas del tablero",
    "tablero_lleno": "Marca las 16 cartas de tu tablero",
}

ETIQUETAS_MODO = {
    "manual": "Manual",
    "auto": "Automático",
}

ETIQUETAS_DIFICULTAD = {
    "facil": f"Fácil ({DIFICULTADES['facil']} s)",
    "normal": f"Normal ({DIFICULTADES['normal']} s)",
    "dificil": f"Difícil ({DIFICULTADES['dificil']} s)",
}

ETIQUETAS_ESTADO = {
    "espera": "En espera",
    "en_juego": "En juego",
    "terminada": "Terminada",
}


class SalaError(ApiError):
    """Error de validación o estado de sala con código HTTP asociado."""


def normalizar_codigo(codigo):
    """Limpia espacios y convierte el código a mayúsculas."""
    if not isinstance(codigo, str):
        raise SalaError(400, "Ingresa el código de la sala.")
    limpio = "".join(codigo.split()).upper()
    if not limpio or "\0" in limpio:
        raise SalaError(400, "Ingresa el código de la sala.")
    if len(limpio) > MAX_LARGO_CODIGO:
        raise SalaError(400, "El código de sala no es válido.")
    return limpio


def normalizar_nombre(nombre):
    """Valida y limpia espacios redundantes del nombre visible."""
    if not isinstance(nombre, str):
        raise SalaError(400, "Ingresa tu nombre para continuar.")
    limpio = " ".join(nombre.split())
    if not limpio or "\0" in limpio:
        raise SalaError(400, "Ingresa tu nombre para continuar.")
    if len(limpio) > MAX_LARGO_NOMBRE:
        raise SalaError(
            400, f"El nombre no puede tener más de {MAX_LARGO_NOMBRE} caracteres."
        )
    return limpio


def generar_codigo_sala():
    """Genera un código aleatorio de 6 caracteres fáciles de dictar."""
    return "".join(secrets.choice(ALFABETO_CODIGO) for _ in range(LARGO_CODIGO))


def _validar_opcion(campo, valor, validos):
    if not isinstance(valor, str) or valor not in validos:
        raise SalaError(
            400,
            f"Opción inválida para {campo}. Opciones válidas: {', '.join(validos)}.",
        )
    return valor


def buscar_sala(codigo, bloquear=False):
    """Busca una partida por su código (sin importar mayúsculas ni espacios)."""
    codigo_norm = normalizar_codigo(codigo)
    consulta = select(Game).where(Game.code == codigo_norm)
    if bloquear:
        consulta = consulta.with_for_update().execution_options(populate_existing=True)
    partida = db.session.execute(consulta).scalar_one_or_none()
    if partida is None:
        raise SalaError(
            404,
            f"No existe una sala con el código {codigo_norm}. Verifica el código con tu profesor.",
        )
    return partida


def crear_sala(
    nombre_profesor=None,
    figure="fila",
    difficulty="normal",
    mode="manual",
    usuario_autenticado=None,
    salas_anfitrion=frozenset(),
):
    """Crea una nueva partida en estado de espera para un profesor autenticado."""
    if usuario_autenticado is None or usuario_autenticado.is_guest:
        raise SalaError(401, "Debes iniciar sesión como profesor para crear una sala.")
    if usuario_autenticado.role != "profesor":
        raise SalaError(403, "Solo un profesor autenticado puede crear una sala.")

    figura_val = _validar_opcion("figura", figure, FIGURAS)
    dificultad_val = _validar_opcion("dificultad", difficulty, DIFICULTADES_VALIDAS)
    modo_val = _validar_opcion("modo", mode, MODOS)
    profesor = usuario_autenticado

    for _ in range(10):
        codigo = generar_codigo_sala()
        partida = Game(
            code=codigo,
            host_id=profesor.id,
            figure=figura_val,
            difficulty=dificultad_val,
            mode=modo_val,
            seed=secrets.randbelow(MAX_SEMILLA),
        )
        try:
            with db.session.begin_nested():
                db.session.add(partida)
            break
        except IntegrityError:
            continue
    else:
        raise SalaError(
            503, "No se pudo generar un código único; intenta nuevamente."
        )

    db.session.commit()
    return partida, profesor


def incorporar_jugador(partida, usuario_autenticado=None, nombre_jugador=None):
    """Recupera o asigna un tablero con la fila de la partida ya bloqueada."""
    tablero = tablero_de_sesion(partida, usuario_autenticado)
    if tablero is not None:
        db.session.commit()
        return tablero, False
    if partida.status == "terminada":
        raise SalaError(409, "La partida ya terminó; ya no es posible unirse.")

    nombre = (
        usuario_autenticado.nombre_visible
        if usuario_autenticado is not None
        else nombre_jugador
    )
    if usuario_autenticado is None or usuario_autenticado.id != partida.host_id:
        mismo_nombre_anfitrion = db.session.scalar(select(
            func.loteria_canonical_name(partida.host.nombre_visible)
            == func.loteria_canonical_name(nombre)
        ))
        if mismo_nombre_anfitrion:
            raise SalaError(409, "Ese nombre ya está en uso en esta sala. Elige otro nombre.")
    coincidencia = db.session.scalar(
        select(Board.id)
        .join(Board.user)
        .where(
            Board.game_id == partida.id,
            func.loteria_canonical_name(func.coalesce(User.display_name, User.username))
            == func.loteria_canonical_name(nombre),
        )
        .limit(1)
    )
    if coincidencia is not None:
        raise SalaError(409, "Ese nombre ya está en uso en esta sala. Elige otro nombre.")

    jugador = usuario_autenticado
    if jugador is None:
        jugador = User(
            username=f"inv_{partida.code}_{secrets.token_hex(16)}",
            display_name=nombre,
            password_hash=_SIN_PASSWORD,
            role="jugador",
        )
    semilla = secrets.randbelow(MAX_SEMILLA)
    tablero = Board(game=partida, user=jugador, seed=semilla)
    tablero.cards = [
        BoardCard(card_id=carta, position=posicion)
        for posicion, carta in enumerate(generar_tablero(semilla))
    ]
    db.session.add(tablero)
    db.session.commit()
    return tablero, True


def unirse_a_sala(codigo, nombre_jugador, usuario_autenticado=None):
    """Une un alumno a una sala por código, usando solo su identidad autorizada."""
    nombre = normalizar_nombre(nombre_jugador) if usuario_autenticado is None else None
    partida = buscar_sala(codigo, bloquear=True)
    tablero, creado = incorporar_jugador(partida, usuario_autenticado, nombre)
    return partida, tablero, tablero.user, creado

def listar_jugadores_sala(partida):
    """Devuelve los nombres visibles de los jugadores unidos en orden de llegada."""
    tableros = db.session.scalars(
        select(Board)
        .options(joinedload(Board.user))
        .where(Board.game_id == partida.id)
        .order_by(Board.id)
    ).all()
    return [t.user.nombre_visible for t in tableros]


def resumen_sala(partida):
    """Diccionario serializable con la información de la sala y jugadores."""
    jugadores = listar_jugadores_sala(partida)
    cantadas = db.session.scalar(
        select(func.count())
        .select_from(CalledCard)
        .where(CalledCard.game_id == partida.id)
    )
    return {
        "code": partida.code,
        "host": partida.host.nombre_visible,
        "status": partida.status,
        "status_label": ETIQUETAS_ESTADO.get(partida.status, partida.status),
        "figure": partida.figure,
        "figure_label": ETIQUETAS_FIGURA.get(partida.figure, partida.figure),
        "figure_description": DESCRIPCIONES_FIGURA.get(partida.figure, ""),
        "mode": partida.mode,
        "mode_label": ETIQUETAS_MODO.get(partida.mode, partida.mode),
        "difficulty": partida.difficulty,
        "difficulty_label": ETIQUETAS_DIFICULTAD.get(
            partida.difficulty, partida.difficulty
        ),
        "interval_seconds": DIFICULTADES[partida.difficulty],
        "players_count": len(jugadores),
        "players": jugadores,
        "called_count": cantadas,
        "remaining": TOTAL_CARTAS - cantadas,
    }

## nuevo
##
