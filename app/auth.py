"""Autenticación real basada en sesiones de Flask y contraseñas con hash.

Reemplaza el esquema temporal basado en `X-User-Id` manteniendo la misma
interfaz (`require_host` y `require_player` dejan al usuario en `g.user`),
para que las rutas de `/api/games` funcionen sin cambios.
"""

from functools import wraps

from flask import g, session
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

from app.db import db
from app.errors import ApiError
from app.models import ROLES, User

SESSION_USER_ID = "user_id"
SESSION_USER_TOKEN = "user_token"
SESSION_GUEST_USERNAME = "guest_username"
# Ids de los tableros que obtuvo ESTE navegador entrando como invitado, junto
# con su semilla (token) para invalidar cookies tras una limpieza de BD.
SESSION_TABLEROS_INVITADO = "tableros_invitado"
SESSION_TABLEROS_TOKENS = "tableros_invitado_tokens"
SESSION_SALAS_ANFITRION = "salas_anfitrion"
MAX_IDS_EN_SESION = 20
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
    if not limpio:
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

    existente = (
        db.session.query(User)
        .filter(
            User.is_guest.is_(False),
            func.lower(User.username) == nombre.lower(),
        )
        .one_or_none()
    )
    if existente is not None:
        raise ApiError(409, "Ese nombre de usuario ya está registrado.")

    usuario = User(
        username=nombre,
        display_name=None,
        is_guest=False,
        password_hash=generate_password_hash(clave),
        role=rol,
    )
    try:
        with db.session.begin_nested():
            db.session.add(usuario)
    except IntegrityError as exc:
        raise ApiError(409, "Ese nombre de usuario ya está registrado.") from exc

    db.session.commit()
    return usuario


def autenticar_usuario(username, password):
    """Verifica credenciales y devuelve el usuario si son válidas."""
    nombre = normalizar_username(username)
    if not isinstance(password, str) or not password:
        raise ApiError(400, "Ingresa tu contraseña.")

    usuario = (
        db.session.query(User)
        .filter(
            User.is_guest.is_(False),
            func.lower(User.username) == nombre.lower(),
        )
        .one_or_none()
    )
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
        session.clear()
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


def usuario_o_invitado_actual():
    """Usuario autenticado, o el invitado que entró a una sala solo con su nombre.

    `/salas/unirse` deja en la sesión `guest_username` (identidad interna única)
    y `role='jugador'` para alumnos sin cuenta. Una cuenta registrada con
    contraseña siempre necesita sesión autenticada (`user_id` + `user_token`).
    """
    usuario = usuario_actual()
    if usuario is not None:
        return usuario
    guest_username = session.get(SESSION_GUEST_USERNAME)
    if (
        session.get("role") != "jugador"
        or not isinstance(guest_username, str)
        or not guest_username
    ):
        return None
    invitado = (
        db.session.query(User)
        .filter_by(username=guest_username, role="jugador", is_guest=True)
        .one_or_none()
    )
    if invitado is None or not invitado.password_hash.startswith("!"):
        return None
    return invitado


def _ids_en_sesion(clave):
    ids = session.get(clave)
    if not isinstance(ids, list):
        return frozenset()
    return frozenset(i for i in ids if type(i) is int)


def _recordar_id_en_sesion(clave, nuevo_id):
    """Agrega `nuevo_id` a la lista `clave` de la sesión (solo los más recientes)."""
    ids = [i for i in (session.get(clave) or []) if type(i) is int and i != nuevo_id]
    ids.append(nuevo_id)
    session[clave] = ids[-MAX_IDS_EN_SESION:]


def tableros_invitado_en_sesion():
    """Ids de tableros de invitado que pertenecen a este navegador."""
    return _ids_en_sesion(SESSION_TABLEROS_INVITADO)


def tableros_invitado_tokens():
    """Mapa `{str(tablero_id): int(seed)}` para validar tableros de invitado."""
    raw = session.get(SESSION_TABLEROS_TOKENS)
    if not isinstance(raw, dict):
        return {}
    return {str(k): v for k, v in raw.items() if type(v) is int}


def recordar_tablero_invitado(tablero_id, seed=None):
    """Vincula `tablero_id` (y su `seed` si está disponible) a la sesión de este navegador."""
    _recordar_id_en_sesion(SESSION_TABLEROS_INVITADO, tablero_id)
    if type(seed) is int:
        tokens = dict(tableros_invitado_tokens())
        tokens[str(tablero_id)] = seed
        activos = {str(i) for i in (session.get(SESSION_TABLEROS_INVITADO) or [])}
        session[SESSION_TABLEROS_TOKENS] = {
            k: v for k, v in tokens.items() if k in activos
        }


def salas_anfitrion_en_sesion():
    """Ids de las salas que creó este navegador."""
    return _ids_en_sesion(SESSION_SALAS_ANFITRION)


def recordar_sala_anfitrion(partida_id):
    """Vincula la sala `partida_id` al navegador del profesor que la creó."""
    _recordar_id_en_sesion(SESSION_SALAS_ANFITRION, partida_id)


def es_anfitrion_de(partida):
    """¿La sesión actual es el profesor autenticado dueño de `partida`?"""
    usuario = usuario_actual()
    if usuario is None or usuario.role != "profesor":
        return False
    return partida.host_id == usuario.id


def puede_usar_tablero(tablero):
    """¿La sesión actual puede ver y reclamar con `tablero`?"""
    usuario = usuario_actual()
    if usuario is not None:
        return tablero.user_id == usuario.id
    if tablero.id not in tableros_invitado_en_sesion():
        return False
    tokens = tableros_invitado_tokens()
    return tokens.get(str(tablero.id)) == tablero.seed


def require_player_o_invitado(vista):
    """Rutas del jugador que también puede usar un invitado de sala (sin cuenta)."""

    @wraps(vista)
    def envoltura(*args, **kwargs):
        usuario = usuario_o_invitado_actual()
        if usuario is None:
            raise ApiError(401, "Debes iniciar sesión o entrar a la sala para continuar.")
        g.user = usuario
        return vista(*args, **kwargs)

    return envoltura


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