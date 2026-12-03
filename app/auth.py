"""Autenticación real basada en sesiones de Flask y contraseñas con hash.

Reemplaza el esquema temporal basado en `X-User-Id` manteniendo la misma
interfaz (`require_host` y `require_player` dejan al usuario en `g.user`),
para que las rutas de `/api/games` funcionen sin cambios.
"""

from functools import wraps

from flask import g, session
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

from app.db import db
from app.errors import ApiError
from app.models import ROLES, User

SESSION_USER_ID = "user_id"
# Ids de los tableros que obtuvo ESTE navegador entrando como invitado, y de
# las salas que creó con un profesor sin cuenta. La sesión de Flask va
# firmada, así que otro navegador no puede inventarla: escribir el mismo
# nombre en otro celular no da el tablero ni el lobby de nadie.
SESSION_TABLEROS_INVITADO = "tableros_invitado"
SESSION_SALAS_ANFITRION = "salas_anfitrion"
MAX_IDS_EN_SESION = 20
MIN_LARGO_PASSWORD = 6
MAX_LARGO_PASSWORD = 128
MAX_LARGO_USERNAME = 80

# Ningún hash real empieza con "!": bloquea inicio de sesión con hashes temporales.
_SIN_PASSWORD = "!temporal-sin-password"


def normalizar_username(username):
    """Limpia y valida el nombre de usuario."""
    if not isinstance(username, str):
        raise ApiError(400, "Ingresa un nombre de usuario.")
    limpio = username.strip()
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

    if db.session.query(User).filter_by(username=nombre).one_or_none() is not None:
        raise ApiError(409, "Ese nombre de usuario ya está registrado.")

    usuario = User(
        username=nombre,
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

    usuario = db.session.query(User).filter_by(username=nombre).one_or_none()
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
    session["username"] = usuario.username
    session["role"] = usuario.role


def cerrar_sesion():
    """Elimina la sesión actual."""
    session.clear()


def usuario_actual():
    """Devuelve el usuario autenticado en la sesión actual, o None."""
    user_id = session.get(SESSION_USER_ID)
    if type(user_id) is not int:
        return None
    usuario = db.session.get(User, user_id)
    if usuario is None:
        session.clear()
        return None
    return usuario


def usuario_json(usuario):
    """Representación pública segura del usuario (sin exponer password_hash)."""
    return {
        "id": usuario.id,
        "username": usuario.username,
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

    `/salas/unirse` deja en la sesión `username` y `role` (sin `user_id`) para
    los alumnos sin cuenta. Esa identidad solo se acepta si corresponde a un
    usuario de acceso rápido (sin contraseña real): una cuenta registrada con
    contraseña siempre necesita sesión autenticada.
    """
    usuario = usuario_actual()
    if usuario is not None:
        return usuario
    nombre = session.get("username")
    if session.get("role") != "jugador" or not isinstance(nombre, str) or not nombre:
        return None
    invitado = (
        db.session.query(User).filter_by(username=nombre, role="jugador").one_or_none()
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


def recordar_tablero_invitado(tablero_id):
    """Vincula `tablero_id` a la sesión de este navegador."""
    _recordar_id_en_sesion(SESSION_TABLEROS_INVITADO, tablero_id)


def salas_anfitrion_en_sesion():
    """Ids de las salas que creó este navegador con un profesor sin cuenta."""
    return _ids_en_sesion(SESSION_SALAS_ANFITRION)


def recordar_sala_anfitrion(partida_id):
    """Vincula la sala `partida_id` al navegador del profesor que la creó."""
    _recordar_id_en_sesion(SESSION_SALAS_ANFITRION, partida_id)


def es_anfitrion_de(partida):
    """¿La sesión actual es el profesor de `partida`?

    Una cuenta autenticada lo es si es el `host_id`. Un profesor sin cuenta
    (solo nombre) solo desde el navegador donde creó la sala: escribir su
    nombre en otro navegador no da acceso al lobby.
    """
    usuario = usuario_actual()
    if usuario is not None:
        return partida.host_id == usuario.id
    return partida.id in salas_anfitrion_en_sesion()


def puede_usar_tablero(tablero):
    """¿La sesión actual puede ver y reclamar con `tablero`?

    Una cuenta autenticada usa los tableros de su `user_id`. Un invitado (solo
    nombre) únicamente los que obtuvo desde este mismo navegador, para que otro
    celular no se quede con un tablero ajeno escribiendo el mismo nombre.
    """
    usuario = usuario_actual()
    if usuario is not None:
        return tablero.user_id == usuario.id
    return tablero.id in tableros_invitado_en_sesion()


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