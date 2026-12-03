"""Comandos de consola: `flask init-db` y `flask seed-cards`."""

import click
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError

from app.db import db
from app.identity_schema import (
    NORMALIZACION_SQL, SESSION_TOKEN_DEFAULT, TRIGGER_TABLEROS, TRIGGER_USUARIOS,
    UUID_DEFAULT, instalar_identidad, proteger_public_id,
)
from app.models import Card

# Las 54 cartas tradicionales de la lotería mexicana; el índice + 1 es su número.
CARTAS_TRADICIONALES = (
    "El Gallo", "El Diablito", "La Dama", "El Catrín", "El Paraguas",
    "La Sirena", "La Escalera", "La Botella", "El Barril", "El Árbol",
    "El Melón", "El Valiente", "El Gorrito", "La Muerte", "La Pera",
    "La Bandera", "El Bandolón", "El Violoncello", "La Garza", "El Pájaro",
    "La Mano", "La Bota", "La Luna", "El Cotorro", "El Borracho",
    "El Negrito", "El Corazón", "La Sandía", "El Tambor", "El Camarón",
    "Las Jaras", "El Músico", "La Araña", "El Soldado", "La Estrella",
    "El Cazo", "El Mundo", "El Apache", "El Nopal", "El Alacrán",
    "La Rosa", "La Calavera", "La Campana", "El Cantarito", "El Venado",
    "El Sol", "La Corona", "La Chalupa", "El Pino", "El Pescado",
    "La Palma", "La Maceta", "El Arpa", "La Rana",
)


def _columnas(conexion, tabla):
    return {columna["name"]: columna for columna in inspect(conexion).get_columns(tabla)}


def _ejecutar(conexion, sql):
    return conexion.execute(text(sql))


def _candado(conexion):
    # Una transacción y una conexión para inspección, creación, DDL y verificación.
    _ejecutar(conexion, "SET LOCAL lock_timeout = '10s'")
    _ejecutar(conexion, "SELECT pg_advisory_xact_lock(152313503, 3)")


def _comprobar_duplicados(conexion):
    encontrados = []
    for tabla, campos in (("called_cards", 'game_id, "order"'), ("winners", "game_id")):
        conflictos = _ejecutar(conexion, f"""
            SELECT {campos}, count(*) AS filas
            FROM {tabla} GROUP BY {campos} HAVING count(*) > 1
            ORDER BY {campos} LIMIT 20
        """).all()
        if conflictos:
            encontrados.append(f"{tabla} ({campos}, filas): {conflictos}")
    if encontrados:
        raise click.ClickException(
            "Grupos históricos duplicados (hasta 20 por tabla). "
            + " | ".join(encontrados)
            + ". Resolver con evidencia antes de reintentar."
        )


def _migrar_usuarios(conexion):
    columnas = _columnas(conexion, "users")
    nuevas = {
        "display_name": "VARCHAR(80)",
        "is_guest": "BOOLEAN NOT NULL DEFAULT false",
        "canonical_username": "TEXT",
        "session_token": f"VARCHAR(32) NOT NULL DEFAULT {SESSION_TOKEN_DEFAULT}",
    }
    cambios = []
    for nombre, definicion in nuevas.items():
        if nombre not in columnas:
            _ejecutar(conexion, f"ALTER TABLE users ADD COLUMN {nombre} {definicion}")
            cambios.append(f"users.{nombre}")

    if "session_token" in columnas and not columnas["session_token"]["default"]:
        # Versiones anteriores usaban tanto md5(random()) como Python. Rotar
        # todos los tokens de ese esquema corta las sesiones ya emitidas.
        _ejecutar(conexion, f"ALTER TABLE users ALTER COLUMN session_token SET DEFAULT {SESSION_TOKEN_DEFAULT}")
        _ejecutar(conexion, "UPDATE users SET session_token = DEFAULT")
        _ejecutar(conexion, "ALTER TABLE users ALTER COLUMN session_token SET NOT NULL")
        cambios.append("users.session_token (rotación)")

    if "canonical_username" not in columnas:
        _ejecutar(conexion, NORMALIZACION_SQL)
        _ejecutar(conexion, """
            UPDATE users SET is_guest = left(password_hash, 1) = '!',
                display_name = CASE WHEN left(password_hash, 1) = '!'
                                    THEN coalesce(display_name, username) ELSE display_name END
            WHERE is_guest IS DISTINCT FROM (left(password_hash, 1) = '!')
                OR (left(password_hash, 1) = '!' AND display_name IS NULL)
        """)
        # Un representante por grupo reserva su nombre canónico. Las demás
        # cuentas conservan el acceso exacto y todas sus relaciones.
        _ejecutar(conexion, """
            WITH representantes AS (
                SELECT min(id) AS id, loteria_canonical_name(username) AS canon
                FROM users WHERE NOT is_guest GROUP BY loteria_canonical_name(username)
            )
            UPDATE users SET canonical_username = representantes.canon
            FROM representantes WHERE users.id = representantes.id
        """)
        instalar_identidad(conexion)
    return cambios


def _migrar_tableros(conexion):
    columnas = _columnas(conexion, "boards")
    cambios = []
    for nombre in ("public_id", "guest_token"):
        if nombre not in columnas:
            _ejecutar(conexion, f"ALTER TABLE boards ADD COLUMN {nombre} UUID NOT NULL DEFAULT {UUID_DEFAULT}")
            cambios.append(f"boards.{nombre}")
    if "public_id" not in columnas:
        proteger_public_id(conexion)
    return cambios


_UNICOS = {
    "users": {
        "uq_users_session_token": ("session_token",),
        "uq_users_canonical_username": ("canonical_username",),
    },
    "boards": {
        "uq_boards_public_id": ("public_id",),
        "uq_boards_guest_token": ("guest_token",),
    },
    "called_cards": {"uq_called_cards_game_order": ("game_id", "order")},
    "winners": {"uq_winners_game": ("game_id",)},
}
_COLUMNAS_IDENTIDAD = {
    "users": {
        "display_name": ("VARCHAR(80)", True, None),
        "is_guest": ("BOOLEAN", False, "false"),
        "canonical_username": ("TEXT", True, None),
        "session_token": ("VARCHAR(32)", False, SESSION_TOKEN_DEFAULT),
    },
    "boards": {
        "public_id": ("UUID", False, UUID_DEFAULT),
        "guest_token": ("UUID", False, UUID_DEFAULT),
    },
}


def _indices_validos(conexion, tabla):
    return set(conexion.execute(text("""
        SELECT indice.relname FROM pg_index AS definicion
        JOIN pg_class AS indice ON indice.oid = definicion.indexrelid
        WHERE definicion.indrelid = to_regclass(:tabla)
          AND definicion.indisunique AND definicion.indisvalid AND definicion.indisready
          AND definicion.indpred IS NULL AND definicion.indexprs IS NULL
    """), {"tabla": tabla}).scalars())


def _normalizar_default(definicion):
    if definicion is None:
        return None
    # pg_get_expr agrega paréntesis y casts explícitos a literales de texto.
    return definicion.replace("::text", "").replace("(", "").replace(")", "").replace(" ", "")


def _verificar_esquema(conexion):
    faltantes = set(db.metadata.tables) - set(inspect(conexion).get_table_names())
    if faltantes:
        raise click.ClickException(f"Faltan tablas: {', '.join(sorted(faltantes))}.")
    for tabla, esperado in _COLUMNAS_IDENTIDAD.items():
        columnas = _columnas(conexion, tabla)
        for nombre, (tipo, nullable, default) in esperado.items():
            col = columnas.get(nombre)
            if col is None or (
                str(col["type"]), col["nullable"], _normalizar_default(col["default"])
            ) != (tipo, nullable, _normalizar_default(default)):
                raise click.ClickException(f"Definición inesperada: {tabla}.{nombre}.")

    for tabla, esperado in _UNICOS.items():
        reflejados = {indice["name"]: indice for indice in inspect(conexion).get_indexes(tabla)}
        disponibles = _indices_validos(conexion, tabla)
        for nombre, columnas in esperado.items():
            if nombre not in disponibles or tuple(reflejados[nombre]["column_names"]) != columnas:
                raise click.ClickException(f"Índice único requerido inválido: {tabla}.{nombre}.")

    for tabla, nombre, funcion in (
        ("users", TRIGGER_USUARIOS, "loteria_classify_user()"),
        ("boards", TRIGGER_TABLEROS, "loteria_keep_board_public_id()"),
    ):
        trigger_activo = conexion.execute(text("""
            SELECT EXISTS (
                SELECT 1 FROM pg_trigger WHERE tgrelid = to_regclass(:tabla)
                  AND tgname = :nombre AND tgenabled IN ('O', 'A')
                  AND tgfoid = to_regprocedure(:funcion)
            )
        """), {"tabla": tabla, "nombre": nombre, "funcion": funcion}).scalar_one()
        if not trigger_activo:
            raise click.ClickException(f"Falta el trigger requerido: {tabla}.{nombre}.")

    inconsistentes = _ejecutar(conexion, """
        SELECT min(id) AS id FROM users
        GROUP BY is_guest, loteria_canonical_name(username)
        HAVING (NOT is_guest AND count(canonical_username) <> 1)
            OR bool_or(NOT is_guest AND loteria_canonical_name(username) = '')
            OR bool_or(is_guest IS DISTINCT FROM (left(password_hash, 1) = '!'))
            OR bool_or(canonical_username IS NOT NULL AND
                       (is_guest OR canonical_username <> loteria_canonical_name(username)))
        ORDER BY id LIMIT 20
    """).scalars().all()
    if inconsistentes:
        raise click.ClickException(f"Identidades incoherentes, IDs representativos: {inconsistentes}.")


def _reportar_conflictos(conexion):
    conflictos = _ejecutar(conexion, """
        SELECT (array_agg(id ORDER BY id))[1:20], count(*) FROM users WHERE NOT is_guest
        GROUP BY loteria_canonical_name(username) HAVING count(*) > 1
        ORDER BY min(id) LIMIT 20
    """).all()
    if conflictos:
        click.echo(
            f"Cuentas históricas que requieren nombre exacto "
            f"(IDs y total de cuentas; hasta 20 grupos): {conflictos}."
        )
    salas = _ejecutar(conexion, """
        SELECT b.game_id, count(*) FROM boards b JOIN users u ON u.id = b.user_id
        GROUP BY b.game_id, loteria_canonical_name(coalesce(u.display_name, u.username))
        HAVING count(*) > 1 ORDER BY b.game_id LIMIT 20
    """).all()
    if salas:
        click.echo(f"Salas con homónimos históricos (ID de partida, tableros; hasta 20 grupos): {salas}.")


def _migrar(conexion, crear=False):
    _candado(conexion)
    existentes = set(inspect(conexion).get_table_names())
    faltantes = set(db.metadata.tables) - existentes
    if crear and faltantes:
        db.metadata.create_all(bind=conexion)
    elif faltantes:
        raise click.ClickException("Faltan tablas. Ejecuta init-db para inicializar la base.")

    _comprobar_duplicados(conexion)
    cambios = _migrar_usuarios(conexion) + _migrar_tableros(conexion)
    for tabla, requeridos in _UNICOS.items():
        nombres = {i["name"] for i in inspect(conexion).get_indexes(tabla)}
        for nombre, columnas in requeridos.items():
            if nombre not in nombres:
                campos = ", ".join(f'"{columna}"' for columna in columnas)
                _ejecutar(conexion, f"ALTER TABLE {tabla} ADD CONSTRAINT {nombre} UNIQUE ({campos})")
                cambios.append(f"{tabla}.{nombre}")
    _verificar_esquema(conexion)
    _reportar_conflictos(conexion)
    return sorted(faltantes), cambios


def _ejecutar_migracion(crear=False):
    try:
        with db.engine.begin() as conexion:
            return _migrar(conexion, crear=crear)
    except DBAPIError as exc:
        estado = getattr(exc.orig, "pgcode", None) or getattr(exc.orig, "sqlstate", None)
        raise click.ClickException(f"Migración revertida por error PostgreSQL ({estado or 'sin SQLSTATE'}).") from exc


def migrar_esquema():
    """Actualiza y verifica un esquema existente en una transacción."""
    return _ejecutar_migracion()[1]


@click.command("init-db")
def init_db():
    """Inicializa y verifica las siete tablas dentro de la misma transacción."""
    creadas, migradas = _ejecutar_migracion(crear=True)
    if creadas:
        click.echo(f"Tablas creadas ({len(creadas)}): {', '.join(creadas)}")
    if migradas:
        click.echo(f"Migraciones aplicadas ({len(migradas)}): {', '.join(migradas)}")
    if not creadas and not migradas:
        click.echo("Todas las tablas y columnas ya estaban actualizadas.")


@click.command("migrate-db")
def migrate_db():
    """Actualiza un esquema existente."""
    migradas = migrar_esquema()
    if migradas:
        click.echo(f"Migraciones aplicadas ({len(migradas)}): {', '.join(migradas)}")
    else:
        click.echo("No había migraciones pendientes.")


@click.command("verify-db")
@click.option("--require-cards", is_flag=True, help="Exige el catálogo completo de cartas.")
def verify_db(require_cards):
    """Verifica la estructura e identidad sin aplicar cambios."""
    with db.engine.begin() as conexion:
        _ejecutar(conexion, "SET TRANSACTION READ ONLY")
        _candado(conexion)
        _verificar_esquema(conexion)
        if require_cards:
            ids = _ejecutar(conexion, "SELECT id FROM cards ORDER BY id").scalars().all()
            if ids != list(range(1, len(CARTAS_TRADICIONALES) + 1)):
                raise click.ClickException("El catálogo de recuperación requiere las 54 cartas.")
        _reportar_conflictos(conexion)
        click.echo("Esquema de identidad verificado.")

@click.command("seed-cards")
def seed_cards():
    """Carga las 54 cartas (idempotente). Crea las tablas si faltan."""
    if not set(db.metadata.tables) <= set(inspect(db.engine).get_table_names()):
        creadas, _ = _ejecutar_migracion(crear=True)
        click.echo(
            f"Aviso: faltaban tablas y se crearon ({', '.join(creadas)}). "
            "Usa `flask --app run init-db` para crearlas."
        )
    _candado(db.session)
    nuevas = actualizadas = 0
    for numero, nombre in enumerate(CARTAS_TRADICIONALES, start=1):
        carta = db.session.get(Card, numero)
        if carta is None:
            db.session.add(Card(id=numero, name=nombre))
            nuevas += 1
        elif carta.name != nombre:
            carta.name = nombre
            actualizadas += 1
    db.session.commit()
    click.echo(
        f"Cartas: {nuevas} nuevas, {actualizadas} actualizadas, "
        f"{db.session.query(Card).count()} en total."
    )


def register_cli(app):
    app.cli.add_command(init_db)
    app.cli.add_command(migrate_db)
    app.cli.add_command(seed_cards)
    app.cli.add_command(verify_db)
