"""Identidad persistente compartida por el esquema nuevo y las migraciones."""

from sqlalchemy import text


# gen_random_uuid() pertenece al núcleo de PostgreSQL 16. Eliminar los guiones
# conserva el formato de 32 caracteres de las sesiones existentes.
SESSION_TOKEN_DEFAULT = "replace(gen_random_uuid()::text, '-', '')"
UUID_DEFAULT = "gen_random_uuid()"

# Mismos separadores que str.split() sin argumentos, incluida la separación
# Unicode. La comparación de mayúsculas siempre la hace PostgreSQL.
_ESPACIOS = "".join(
    f"\\{codigo:04x}"
    for codigo in (
        *range(9, 14), *range(28, 33), 0x85, 0xA0, 0x1680,
        *range(0x2000, 0x200B), 0x2028, 0x2029, 0x202F, 0x205F, 0x3000,
    )
)
NORMALIZACION_SQL = f"""
CREATE OR REPLACE FUNCTION loteria_canonical_name(nombre text)
RETURNS text LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE AS $sql$
    SELECT lower(btrim(regexp_replace(
        translate(nombre, U&'{_ESPACIOS}', repeat(' ', length(U&'{_ESPACIOS}'))),
        ' +', ' ', 'g'
    )))
$sql$
"""
CLASIFICACION_SQL = """
CREATE OR REPLACE FUNCTION loteria_classify_user()
RETURNS trigger LANGUAGE plpgsql AS $sql$
BEGIN
    NEW.is_guest := left(NEW.password_hash, 1) = '!';
    IF NEW.is_guest THEN
        NEW.display_name := coalesce(NEW.display_name, NEW.username);
        NEW.canonical_username := NULL;
    ELSE
        NEW.canonical_username := loteria_canonical_name(NEW.username);
    END IF;
    RETURN NEW;
END
$sql$
"""
TRIGGER_USUARIOS = "loteria_users_identity"
TRIGGER_SQL = f"""
CREATE OR REPLACE TRIGGER {TRIGGER_USUARIOS}
BEFORE INSERT OR UPDATE OF username, password_hash ON users
FOR EACH ROW EXECUTE FUNCTION loteria_classify_user()
"""
TRIGGER_TABLEROS = "loteria_boards_public_id"
TABLEROS_SQL = """
CREATE OR REPLACE FUNCTION loteria_keep_board_public_id()
RETURNS trigger LANGUAGE plpgsql AS $sql$
BEGIN
    IF NEW.public_id IS DISTINCT FROM OLD.public_id THEN
        RAISE EXCEPTION 'public_id de tablero inmutable' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END
$sql$
"""
TRIGGER_TABLEROS_SQL = f"""
CREATE OR REPLACE TRIGGER {TRIGGER_TABLEROS}
BEFORE UPDATE OF public_id ON boards
FOR EACH ROW EXECUTE FUNCTION loteria_keep_board_public_id()
"""


def instalar_identidad(conexion):
    conexion.execute(text(NORMALIZACION_SQL))
    conexion.execute(text(CLASIFICACION_SQL))
    conexion.execute(text(TRIGGER_SQL))


def instalar_identidad_inicial(_tabla, conexion, **_kwargs):
    instalar_identidad(conexion)


def proteger_public_id(conexion):
    conexion.execute(text(TABLEROS_SQL))
    conexion.execute(text(TRIGGER_TABLEROS_SQL))


def proteger_public_id_inicial(_tabla, conexion, **_kwargs):
    proteger_public_id(conexion)
