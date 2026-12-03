import os

from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

MIN_SECRET_KEY_LENGTH = 32
INSECURE_SECRET_KEYS = frozenset(
    {
        "dev-insegura-cambiar",
        "clave-secreta-falsa-cambiar",
        "changeme",
        "change-me",
        "secret",
        "default",
        "dev",
        "test",
        "test-secret-key",
        "insecure",
    }
)
_VALID_PG_DRIVERS = frozenset({"postgres", "postgresql", "postgresql+psycopg2"})
_LOCAL_DOCKER_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "db"})
_TRUTHY_VALUES = frozenset({"1", "true", "yes", "on"})
# Lista blanca de parámetros de consulta permitidos en DSN PostgreSQL.
# Bloquea parámetros que sobrescriben destino (host, hostaddr, port, dbname,
# service, target_session_attrs, load_balance_hosts) y mantiene compatibilidad
# con TLS (sslmode, certificados CA) y opciones seguras de conexión.
_ALLOWED_PG_QUERY_PARAMS = frozenset(
    {
        "sslmode",
        "sslrootcert",
        "sslcert",
        "sslkey",
        "sslcrl",
        "sslcrldir",
        "sslsni",
        "application_name",
        "connect_timeout",
        "channel_binding",
    }
)


def is_truthy_env(value: str | None) -> bool:
    """Interpreta banderas booleanas de variables de entorno."""
    return (value or "").strip().lower() in _TRUTHY_VALUES


def parse_postgres_url(database_url: str, *, context: str = "configuración") -> URL:
    """Parsea y valida una URL PostgreSQL con SQLAlchemy sin exponer credenciales."""
    raw = (database_url or "").strip()
    if not raw:
        raise RuntimeError(
            f"Configuración inválida ({context}): la URL de PostgreSQL es obligatoria."
        )

    try:
        url = make_url(raw)
    except (ArgumentError, ValueError, TypeError):
        raise RuntimeError(
            f"Configuración inválida ({context}): la URL de PostgreSQL no tiene un formato válido."
        ) from None

    if url.drivername not in _VALID_PG_DRIVERS:
        raise RuntimeError(
            f"Configuración inválida ({context}): la URL debe usar un esquema PostgreSQL válido."
        )

    if not url.host or not url.database:
        raise RuntimeError(
            f"Configuración inválida ({context}): la URL debe incluir host y nombre de base de datos."
        )

    if "," in url.host or ";" in url.host or any(c.isspace() for c in url.host):
        raise RuntimeError(
            f"Configuración inválida ({context}): no se permiten múltiples hosts ni espacios en el host."
        )

    for key, value in url.query.items():
        if isinstance(value, tuple):
            raise RuntimeError(
                f"Configuración inválida ({context}): parámetro de consulta duplicado ({key})."
            )
        if key not in _ALLOWED_PG_QUERY_PARAMS:
            raise RuntimeError(
                f"Configuración inválida ({context}): parámetro de consulta no permitido ({key})."
            )

    return url


def normalize_database_url(url: str | URL) -> str:
    """Fija el driver psycopg2 cuando el DSN usa esquema genérico de PostgreSQL."""
    parsed = make_url(url) if isinstance(url, str) else url
    if parsed.drivername in ("postgres", "postgresql"):
        parsed = parsed.set(drivername="postgresql+psycopg2")
    return parsed.render_as_string(hide_password=False)


class BaseConfig:
    """Configuración base compartida entre entornos."""

    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True}
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_NAME = "loteria_session_v3"


class DevelopmentConfig(BaseConfig):
    """Configuración de desarrollo local."""

    DEBUG = False
    TESTING = False
    SESSION_COOKIE_SECURE = False
    SECRET_KEY = "dev-insegura-cambiar"
    SQLALCHEMY_DATABASE_URI = None

    @classmethod
    def load_from_env(cls, app) -> None:
        """Carga variables de desarrollo en tiempo de ejecución."""
        app.config["DEBUG"] = os.environ.get("FLASK_DEBUG", "0") == "1"
        app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-insegura-cambiar")
        app.config["SQLALCHEMY_DATABASE_URI"] = os.environ.get("DATABASE_URL")


class TestingConfig(BaseConfig):
    """Configuración base de pruebas."""

    DEBUG = False
    TESTING = True
    SESSION_COOKIE_SECURE = False
    SECRET_KEY = "test-secret-key"
    SQLALCHEMY_DATABASE_URI = None

    @classmethod
    def load_from_env(cls, app) -> None:
        """Carga variables de pruebas en tiempo de ejecución sin fallback a DATABASE_URL."""
        app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "test-secret-key")
        app.config["SQLALCHEMY_DATABASE_URI"] = os.environ.get("TEST_DATABASE_URL")


class ProductionConfig(BaseConfig):
    """Configuración estricta para producción."""

    IS_PRODUCTION = True
    DEBUG = False
    TESTING = False
    SESSION_COOKIE_SECURE = True
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SECRET_KEY = None
    SQLALCHEMY_DATABASE_URI = None
    SQLALCHEMY_ENGINE_OPTIONS = {
        "pool_pre_ping": True,
        "pool_size": 5,
        "max_overflow": 5,
    }

    @classmethod
    def validate(
        cls,
        secret_key: str,
        database_url: str,
        *,
        allow_insecure_local_db: bool = False,
    ) -> None:
        """Valida configuración crítica de producción sin exponer secretos."""
        if (
            not secret_key
            or secret_key.lower() in INSECURE_SECRET_KEYS
            or len(secret_key) < MIN_SECRET_KEY_LENGTH
        ):
            raise RuntimeError(
                "Configuración de producción inválida: SECRET_KEY es obligatoria "
                f"y debe tener al menos {MIN_SECRET_KEY_LENGTH} caracteres no triviales."
            )

        try:
            url = parse_postgres_url(database_url, context="producción")
        except RuntimeError:
            raise RuntimeError(
                "Configuración de producción inválida: DATABASE_URL es obligatoria "
                "y debe ser un DSN PostgreSQL válido con host, base de datos y parámetros permitidos."
            ) from None

        sslmode_raw = url.query.get("sslmode")
        if isinstance(sslmode_raw, tuple):
            raise RuntimeError(
                "Configuración de producción inválida: DATABASE_URL contiene parámetros sslmode duplicados."
            )

        sslmode = (sslmode_raw or "").strip().lower()
        host = (url.host or "").strip().lower()
        if sslmode != "verify-full":
            if not (allow_insecure_local_db and host in _LOCAL_DOCKER_HOSTS):
                raise RuntimeError(
                    "Configuración de producción inválida: DATABASE_URL debe exigir TLS "
                    "con verificación de identidad (sslmode=verify-full) para PostgreSQL remoto."
                )

    @classmethod
    def load_from_env(cls, app) -> None:
        """Carga y valida variables obligatorias de producción en la app Flask."""
        secret_key = (os.environ.get("SECRET_KEY") or "").strip()
        database_url = (os.environ.get("DATABASE_URL") or "").strip()
        allow_insecure_local_db = is_truthy_env(
            os.environ.get("ALLOW_INSECURE_LOCAL_DB")
        )
        cls.validate(
            secret_key=secret_key,
            database_url=database_url,
            allow_insecure_local_db=allow_insecure_local_db,
        )

        app.config["SECRET_KEY"] = secret_key
        app.config["SQLALCHEMY_DATABASE_URI"] = normalize_database_url(database_url)
        app.config["DEBUG"] = False
        app.config["TESTING"] = False
        app.config["SESSION_COOKIE_SECURE"] = True
        app.config["SESSION_COOKIE_HTTPONLY"] = True
        app.config["SESSION_COOKIE_SAMESITE"] = "Lax"


# Alias para compatibilidad con importaciones existentes en desarrollo.
Config = DevelopmentConfig

_CONFIG_BY_ENV = {
    "development": DevelopmentConfig,
    "dev": DevelopmentConfig,
    "testing": TestingConfig,
    "test": TestingConfig,
    "production": ProductionConfig,
    "prod": ProductionConfig,
}


def get_config(env_name: str | None = None):
    """Selecciona la clase de configuración según APP_ENV."""
    raw = env_name if env_name is not None else os.environ.get("APP_ENV", "development")
    env = raw.strip().lower()
    if env not in _CONFIG_BY_ENV:
        raise RuntimeError(
            f"Valor de APP_ENV inválido: {raw!r}. "
            "Usa 'development', 'testing' o 'production'."
        )
    return _CONFIG_BY_ENV[env]
