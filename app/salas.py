"""Lógica de salas: crear partida con código y unirse desde el celular.

Reutiliza los mismos modelos (`Game`, `Board`, `BoardCard`, `User`) y reglas
(`generar_tablero`) que la API `/api/games`, de modo que las salas creadas
desde la web y desde la API son completamente interoperables.

La identificación por nombre de usuario es temporal mientras se integra el
login real (mismo esquema que `app/auth.py`).
"""

import secrets

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from app.auth import _SIN_PASSWORD
from app.db import db
from app.errors import ApiError
from app.game import DIFICULTADES, generar_tablero, validar_victoria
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
    Winner,
)
from app.routes.game import _sincronizar_auto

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
    if not limpio:
        raise SalaError(400, "Ingresa el código de la sala.")
    if len(limpio) > MAX_LARGO_CODIGO:
        raise SalaError(400, "El código de sala no es válido.")
    return limpio


def normalizar_nombre(nombre):
    """Valida y limpia espacios redundantes del nombre visible."""
    if not isinstance(nombre, str):
        raise SalaError(400, "Ingresa tu nombre para continuar.")
    limpio = " ".join(nombre.split())
    if not limpio:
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


def _tiene_password_real(usuario):
    return bool(usuario.password_hash) and not usuario.password_hash.startswith("!")


def _verificar_cuenta_protegida(usuario, usuario_autenticado):
    """Si la cuenta ya tiene contraseña real, exige haber iniciado sesión."""
    if _tiene_password_real(usuario) and (
        usuario_autenticado is None or usuario_autenticado.id != usuario.id
    ):
        raise SalaError(
            401,
            "Ese nombre pertenece a una cuenta registrada con contraseña. "
            "Inicia sesión primero para usarlo.",
        )


def _obtener_o_crear_usuario(
    nombre, rol_si_es_nuevo, exigir_rol=None, usuario_autenticado=None
):
    """Obtiene un usuario por nombre o lo crea para acceso rápido en salón.

    Si el usuario ya existe con una contraseña real (registrado vía login),
    exige que la sesión pertenezca a ese mismo usuario.
    """
    usuario = db.session.query(User).filter_by(username=nombre).one_or_none()
    if usuario is None:
        try:
            with db.session.begin_nested():
                usuario = User(
                    username=nombre,
                    password_hash=_SIN_PASSWORD,
                    role=rol_si_es_nuevo,
                )
                db.session.add(usuario)
        except IntegrityError:
            usuario = db.session.query(User).filter_by(username=nombre).one()

    _verificar_cuenta_protegida(usuario, usuario_autenticado)

    if exigir_rol is not None and usuario.role != exigir_rol:
        raise SalaError(
            403,
            "Ese nombre ya está registrado como jugador. Usa un nombre de profesor.",
        )

    db.session.flush()
    return usuario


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


def _es_tablero_del_navegador(tablero, tableros_invitado, tableros_tokens):
    if tablero.id not in tableros_invitado:
        return False
    if tableros_tokens is None:
        return True
    return tableros_tokens.get(str(tablero.id)) == tablero.seed


def unirse_a_sala(
    codigo,
    nombre_jugador,
    usuario_autenticado=None,
    tableros_invitado=frozenset(),
    tableros_tokens=None,
):
    """Une un alumno (autenticado o invitado) a una sala y genera su tablero."""
    codigo_norm = normalizar_codigo(codigo)
    nombre_norm = normalizar_nombre(nombre_jugador)

    # Bloquea la partida primero: si no existe, falla con 404 sin crear usuarios.
    partida = buscar_sala(codigo_norm, bloquear=True)

    if usuario_autenticado is not None:
        tablero_existente = (
            db.session.execute(
                select(Board)
                .options(joinedload(Board.cards).joinedload(BoardCard.card))
                .where(Board.game_id == partida.id, Board.user_id == usuario_autenticado.id)
            )
            .unique()
            .scalar_one_or_none()
        )
        if tablero_existente is not None:
            db.session.commit()
            return partida, tablero_existente, usuario_autenticado, False
        if partida.status == "terminada":
            raise SalaError(409, "La partida ya terminó; ya no es posible unirse.")
        jugador = usuario_autenticado
    else:
        cuenta_registrada = (
            db.session.query(User)
            .filter(
                User.is_guest.is_(False),
                func.lower(User.username) == nombre_norm.lower(),
            )
            .one_or_none()
        )
        if cuenta_registrada is not None:
            raise SalaError(
                401,
                "Ese nombre pertenece a una cuenta registrada con contraseña. "
                "Inicia sesión primero para usarlo.",
            )

        tableros_sala = (
            db.session.execute(
                select(Board)
                .join(User, Board.user_id == User.id)
                .options(
                    joinedload(Board.user),
                    joinedload(Board.cards).joinedload(BoardCard.card),
                )
                .where(
                    Board.game_id == partida.id,
                    func.lower(func.coalesce(User.display_name, User.username))
                    == nombre_norm.lower(),
                )
            )
            .unique()
            .scalars()
            .all()
        )
        for tablero_existente in tableros_sala:
            if _es_tablero_del_navegador(
                tablero_existente, tableros_invitado, tableros_tokens
            ):
                db.session.commit()
                return partida, tablero_existente, tablero_existente.user, False
            raise SalaError(
                409,
                "Ese nombre ya está en uso en esta sala. Si eres tú, vuelve a "
                "entrar desde el mismo celular; si no, elige otro nombre.",
            )

        if partida.status == "terminada":
            raise SalaError(409, "La partida ya terminó; ya no es posible unirse.")

        jugador = User(
            username=f"inv_{partida.code}_{secrets.token_hex(6)}",
            display_name=nombre_norm,
            is_guest=True,
            password_hash=_SIN_PASSWORD,
            role="jugador",
        )
        db.session.add(jugador)
        db.session.flush()

    semilla = secrets.randbelow(MAX_SEMILLA)
    tablero = Board(game_id=partida.id, user_id=jugador.id, seed=semilla)
    tablero.cards = [
        BoardCard(card_id=carta, position=posicion)
        for posicion, carta in enumerate(generar_tablero(semilla))
    ]
    db.session.add(tablero)
    db.session.commit()

    tablero = (
        db.session.execute(
            select(Board)
            .options(joinedload(Board.cards).joinedload(BoardCard.card))
            .where(Board.id == tablero.id)
        )
        .unique()
        .scalar_one()
    )
    return partida, tablero, jugador, True


def obtener_tablero_jugador(partida, username):
    """Devuelve el tablero del jugador en `partida` (con sus cartas), o None."""
    if not username:
        return None
    return (
        db.session.execute(
            select(Board)
            .join(User, Board.user_id == User.id)
            .options(
                joinedload(Board.user),
                joinedload(Board.cards).joinedload(BoardCard.card),
            )
            .where(Board.game_id == partida.id, User.username == username)
        )
        .unique()
        .scalar_one_or_none()
    )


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