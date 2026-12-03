import os
from collections.abc import Mapping

import pytest
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from app import create_app
from config import TestingConfig, normalize_database_url, parse_postgres_url

_LOCAL_OR_CI_TEST_HOSTS = frozenset(
    {"localhost", "127.0.0.1", "::1", "db", "postgres", "postgresql"}
)
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_LIBPQ_REDIRECT_ENV_VARS = (
    "PGHOST",
    "PGHOSTADDR",
    "PGPORT",
    "PGDATABASE",
    "PGSERVICE",
    "PGSERVICEFILE",
    "PGPASSFILE",
    "PGOPTIONS",
)


def _normalize_host(host: str | None) -> str:
    cleaned = (host or "").strip().lower()
    if cleaned in _LOOPBACK_HOSTS:
        return "localhost"
    return cleaned


def _is_disposable_test_db_name(db_name: str) -> bool:
    lowered = db_name.strip().lower()
    return (
        lowered == "loteria_test"
        or lowered.startswith("test_")
        or lowered.endswith("_test")
        or lowered.endswith("-test")
    )


def validate_test_database_url(
    test_db_url: str | None,
    normal_db_url: str | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> str:
    """Valida que TEST_DATABASE_URL apunte a una BD desechable separada de DATABASE_URL."""
    active_env = os.environ if env is None else env
    active_libpq = [var for var in _LIBPQ_REDIRECT_ENV_VARS if (active_env.get(var) or "").strip()]
    if active_libpq:
        raise RuntimeError(
            "Variables ambientales de libpq activas pueden redirigir pruebas destructivas: "
            + ", ".join(active_libpq)
        )

    raw_test = (test_db_url or "").strip()
    if not raw_test:
        raise RuntimeError(
            "Define TEST_DATABASE_URL explícitamente para correr las pruebas de BD "
            "(no se usa DATABASE_URL como respaldo por seguridad)."
        )

    test_url = parse_postgres_url(raw_test, context="pruebas")
    test_target = (
        _normalize_host(test_url.host),
        test_url.port or 5432,
        test_url.database,
    )

    raw_normal = (normal_db_url or "").strip()
    if raw_normal:
        try:
            normal_url = make_url(raw_normal)
        except (ArgumentError, ValueError, TypeError):
            normal_url = None
        if normal_url is not None and normal_url.host and normal_url.database:
            normal_target = (
                _normalize_host(normal_url.host),
                normal_url.port or 5432,
                normal_url.database,
            )
            if test_target == normal_target:
                raise RuntimeError(
                    "TEST_DATABASE_URL no puede coincidir en host, puerto y base de datos "
                    "con DATABASE_URL."
                )

    if not _is_disposable_test_db_name(test_url.database):
        raise RuntimeError(
            "TEST_DATABASE_URL debe apuntar a una base de datos desechable autorizada "
            "(ej. loteria_test, test_* o *_test)."
        )

    host_lower = (test_url.host or "").strip().lower()
    if host_lower not in _LOCAL_OR_CI_TEST_HOSTS:
        raise RuntimeError(
            "TEST_DATABASE_URL debe apuntar a un destino local o de CI autorizado "
            "para pruebas destructivas."
        )

    return normalize_database_url(test_url)


class TestConfig(TestingConfig):
    """Configuración de pruebas.

    Exige TEST_DATABASE_URL explícita para evitar ejecutar pruebas
    destructivas (TRUNCATE) sobre DATABASE_URL de desarrollo o producción.
    """

    TESTING = True
    SQLALCHEMY_DATABASE_URI = None


class UnreachableDBConfig(TestConfig):
    """Apunta a un puerto donde no hay base de datos, para simular una caída."""

    SQLALCHEMY_DATABASE_URI = (
        "postgresql+psycopg2://nadie:nada@127.0.0.1:1/no_existe"
    )


@pytest.fixture
def app():
    env = os.environ.get("APP_ENV", "").strip().lower()
    if env in ("production", "prod"):
        pytest.fail("No ejecutes pruebas con APP_ENV=production.")

    try:
        validated_url = validate_test_database_url(
            os.environ.get("TEST_DATABASE_URL"),
            os.environ.get("DATABASE_URL"),
        )
    except RuntimeError as exc:
        pytest.fail(str(exc))

    class RuntimeTestConfig(TestConfig):
        SQLALCHEMY_DATABASE_URI = validated_url

    return create_app(RuntimeTestConfig)


@pytest.fixture
def db_session(app):
    """Sesión de BD aislada: todo lo que haga la prueba se revierte al final.

    Las tablas se crean de verdad (create_all no borra datos), pero cada
    prueba corre dentro de una transacción externa que se deshace en el
    teardown. Los commit() de la prueba (o de comandos como seed-cards)
    solo liberan un SAVEPOINT, así que la base queda igual que antes.
    """
    from sqlalchemy.orm import scoped_session, sessionmaker

    from app.db import db

    with app.app_context():
        db.create_all()
        connection = db.engine.connect()
        transaction = connection.begin()
        original = db.session
        # Sesión de SQLAlchemy "pura": la de Flask-SQLAlchemy ignora `bind`
        # y siempre usa el engine, lo que saltaría la transacción externa.
        db.session = scoped_session(
            sessionmaker(bind=connection, join_transaction_mode="create_savepoint")
        )
        try:
            yield db.session
        finally:
            db.session.remove()
            db.session = original
            transaction.rollback()
            connection.close()


TABLAS_DE_JUEGO = ("users", "games", "boards", "board_cards", "called_cards", "winners")


@pytest.fixture
def limpia_bd(app):
    """Base real para pruebas que pasan por el client (las rutas hacen commit).

    `db_session` no sirve aquí: la sesión de Flask-SQLAlchemy que usan las
    rutas ignora `bind=connection`. En su lugar:
    - antes: crea las tablas y siembra las 54 cartas con `flask seed-cards`;
    - después: vacía las tablas de juego (TRUNCATE ... RESTART IDENTITY
      CASCADE) y deja las cartas.
    Requiere una base separada y desechable (TEST_DATABASE_URL).
    """
    from sqlalchemy import text

    from app.db import db

    # `seed-cards` no lleva @with_appcontext (el CLI `flask` empuja el
    # contexto por su cuenta), así que el runner de pruebas necesita uno.
    with app.app_context():
        db.create_all()
        resultado = app.test_cli_runner().invoke(args=["seed-cards"])
        assert resultado.exit_code == 0, resultado.output

    yield

    with app.app_context():
        db.session.remove()
        db.session.execute(
            text(f"TRUNCATE {', '.join(TABLAS_DE_JUEGO)} RESTART IDENTITY CASCADE")
        )
        db.session.commit()
        db.session.remove()
        db.engine.dispose()


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def client_sin_db():
    return create_app(UnreachableDBConfig).test_client()
