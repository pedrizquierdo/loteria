"""Autenticación real basada en sesiones de Flask y contraseñas con hash.

Reemplaza el esquema temporal basado en `X-User-Id` manteniendo la misma
interfaz (`require_host` y `require_player` dejan al usuario en `g.user`),
para que las rutas de `/api/games` funcionen sin cambios.
"""

from functools import wraps
from uuid import UUID, uuid4

from flask import g, session
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload
from werkzeug.security import check_password_hash, generate_password_hash

from app.db import db
from app.errors import ApiError
from app.models import ROLES, Board, BoardCard, User

SESSION_USER_ID = "user_id"
SESSION_USER_TOKEN = "user_token"
SESSION_ACCESOS_INVITADO = "accesos_invitado"
MAX_TABLEROS_EN_SESION = 20
MIN_LARGO_PASSWORD = 6
MAX_LARGO_PASSWORD = 128
MAX_LARGO_USERNAME = 80

# Ningún hash real empieza con "!": bloquea inicio de sesión con hashes temporales.
_SIN_PASSWORD = "!temporal-sin-password"


def normalizar_username(username):
    """Limpia espacios redundantes y valida el nombre de usuario."""
    if not isinstance(username, str):
        raise ApiError(400, "Ingresa un nombre de usuario.")
    limpio = " ".join(username.split())
    if not limpio or "\0" in limpio:
        raise ApiError(400, "Ingresa un nombre de usuario.")
    if len(limpio) > MAX_LARGO_USERNAME:
        raise ApiError(
            400,
            f"El nombre de usuario no puede tener más de {MAX_LARGO_USERNAME} caracteres.",
        )
    return limpio


def validar_password(password):
    """Valida que la contraseña cumpla la longitud permitida."""
    if not isinstance(password, str) or not password:
        raise ApiError(400, "Ingresa una contraseña.")
    if len(password) < MIN_LARGO_PASSWORD:
        raise ApiError(
            400, f"La contraseña debe tener al menos {MIN_LARGO_PASSWORD} caracteres."
        )
    if len(password) > MAX_LARGO_PASSWORD:
        raise ApiError(
            400,
            f"La contraseña no puede tener más de {MAX_LARGO_PASSWORD} caracteres.",
        )
    return password


def validar_rol(role):
    """Valida que el rol pertenezca a los roles permitidos."""
    if not isinstance(role, str) or role not in ROLES:
        raise ApiError(
            400, f"Rol inválido: {role!r}. Válidos: {', '.join(ROLES)}."
        )
    return role


def registrar_usuario(username, password, role="jugador"):
    """Crea un usuario nuevo con contraseña hasheada y lo guarda en la base."""
    nombre = normalizar_username(username)
    clave = validar_password(password)
    rol = validar_rol(role)

    usuario = User(
        username=nombre,
        display_name=None,
        is_guest=False,
        password_hash=generate_password_hash(clave),
        role=rol,
    )
    try:
        with db.session.begin_nested():
            # Se conserva el apodo histórico, el ID y sus relaciones. El
            # username técnico de un invitado antiguo libera el nombre exacto.
            invitado = db.session.scalar(
                select(User).where(User.username == nombre, User.is_guest.is_(True))
                .with_for_update()
            )
            if invitado is not None:
                invitado.display_name = invitado.nombre_visible
                invitado.username = f"inv_legacy_{invitado.id}_{uuid4().hex}"
                db.session.flush()
            db.session.add(usuario)
    except IntegrityError as exc:
        restriccion = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
        if restriccion in {"users_username_key", "uq_users_canonical_username"}:
            raise ApiError(409, "Ese nombre de usuario ya está registrado.") from exc
        raise

    db.session.commit()
    return usuario


def autenticar_usuario(username, password):
    """Verifica credenciales y devuelve el usuario si son válidas."""
    nombre = normalizar_username(username)
    if not isinstance(password, str) or not password:
        raise ApiError(400, "Ingresa tu contraseña.")

    cuentas = select(User).where(User.is_guest.is_(False))
    usuario = db.session.scalar(cuentas.where(User.username == username))
    if usuario is None:
        coincidencias = db.session.scalars(cuentas.where(
            func.loteria_canonical_name(User.username) == func.loteria_canonical_name(nombre)
        ).limit(2)).all()
        if len(coincidencias) > 1:
            raise ApiError(409, "El nombre coincide con varias cuentas. Usa tu nombre original exacto.")
        if coincidencias:
            usuario = coincidencias[0]
    if (
        usuario is None
        or usuario.password_hash.startswith("!")
        or not check_password_hash(usuario.password_hash, password)
    ):
        raise ApiError(401, "Usuario o contraseña incorrectos.")

    return usuario


def iniciar_sesion(usuario):
    """Guarda el usuario autenticado en la sesión (limpiando datos previos)."""
    session.clear()
    session[SESSION_USER_ID] = usuario.id
    session[SESSION_USER_TOKEN] = usuario.session_token
    session["username"] = usuario.nombre_visible
    session["role"] = usuario.role


def cerrar_sesion():
    """Elimina la sesión actual."""
    session.clear()


def usuario_actual():
    """Devuelve el usuario autenticado en la sesión actual, o None."""
    user_id = session.get(SESSION_USER_ID)
    user_token = session.get(SESSION_USER_TOKEN)
    if type(user_id) is not int or not isinstance(user_token, str) or not user_token:
        return None
    usuario = db.session.get(User, user_id)
    if usuario is None or usuario.is_guest or usuario.session_token != user_token:
        session.pop(SESSION_USER_ID, None)
        session.pop(SESSION_USER_TOKEN, None)
        return None
    return usuario


def usuario_json(usuario):
    """Representación pública segura del usuario (sin exponer password_hash)."""
    return {
        "id": usuario.id,
        "username": usuario.nombre_visible,
        "role": usuario.role,
    }


def require_login(vista):
    """Exige cualquier usuario autenticado en sesión y lo deja en `g.user`."""

    @wraps(vista)
    def envoltura(*args, **kwargs):
        usuario = usuario_actual()
        if usuario is None:
            raise ApiError(401, "Debes iniciar sesión para continuar.")
        g.user = usuario
        return vista(*args, **kwargs)

    return envoltura


def require_host(vista):
    """Rutas del profesor. Exige sesión autenticada con rol `profesor`."""

    @wraps(vista)
    def envoltura(*args, **kwargs):
        usuario = usuario_actual()
        if usuario is None:
            raise ApiError(401, "Debes iniciar sesión para continuar.")
        if usuario.role != "profesor":
            raise ApiError(403, "Solo un profesor puede hacer esto.")
        g.user = usuario
        return vista(*args, **kwargs)

    return envoltura


def accesos_invitado():
    """Credenciales firmadas del navegador para sus últimos tableros por sala."""
    accesos = session.get(SESSION_ACCESOS_INVITADO)
    return dict(accesos) if isinstance(accesos, list) else {}


def recordar_tablero_invitado(partida, tablero):
    accesos = accesos_invitado()
    accesos.pop(partida.code, None)
    accesos[partida.code] = [tablero.id, tablero.guest_token.hex]
    session[SESSION_ACCESOS_INVITADO] = list(accesos.items())[-MAX_TABLEROS_EN_SESION:]


def es_anfitrion_de(partida):
    usuario = usuario_actual()
    return usuario is not None and usuario.role == "profesor" and partida.host_id == usuario.id


def tablero_de_sesion(partida, usuario, cargar_cartas=False):
    """Devuelve el tablero autorizado para esta partida y esta sesión."""
    consulta = select(Board).where(Board.game_id == partida.id)
    if usuario is not None:
        consulta = consulta.where(Board.user_id == usuario.id)
    else:
        acceso = accesos_invitado().get(partida.code)
        if not isinstance(acceso, list) or len(acceso) != 2:
            return None
        tablero_id, token = acceso
        if type(tablero_id) is not int or not isinstance(token, str) or len(token) != 32:
            return None
        try:
            uuid = UUID(hex=token)
        except ValueError:
            return None
        consulta = consulta.join(Board.user).where(
            Board.id == tablero_id, Board.guest_token == uuid,
            User.is_guest.is_(True), User.role == "jugador",
        )

    if cargar_cartas:
        consulta = consulta.options(joinedload(Board.user), joinedload(Board.cards).joinedload(BoardCard.card))
    return db.session.scalars(consulta).unique().one_or_none()

def require_player(vista):
    """Rutas del jugador. Exige sesión autenticada."""

    @wraps(vista)
    def envoltura(*args, **kwargs):
        usuario = usuario_actual()
        if usuario is None:
            raise ApiError(401, "Debes iniciar sesión para continuar.")
        g.user = usuario
        return vista(*args, **kwargs)

    return envoltura
