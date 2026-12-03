"""Pruebas focalizadas de configuración segura para producción, desarrollo y pruebas."""

import traceback

import pytest

from app import create_app
from config import DevelopmentConfig, ProductionConfig, TestingConfig, get_config, parse_postgres_url
from tests.conftest import validate_test_database_url

VALID_SECRET = "a1b2c3d4e5f6g7h8i9j0k1l2m3n4o5p6"
VALID_DB_URL = "postgresql+psycopg2://user:supersecretpass@db.example.com:5432/loteria?sslmode=verify-full"


def test_production_rechaza_secret_key_ausente(monkeypatch):
    monkeypatch.delenv("SECRET_KEY", raising=False)
    monkeypatch.setenv("DATABASE_URL", VALID_DB_URL)

    with pytest.raises(RuntimeError) as exc_info:
        create_app(ProductionConfig)

    assert "SECRET_KEY" in str(exc_info.value)


@pytest.mark.parametrize(
    "bad_secret",
    [
        "",
        "   ",
        "dev-insegura-cambiar",
        "clave-secreta-falsa-cambiar",
        "demasiado-corta",
    ],
)
def test_production_rechaza_secret_key_insegura_sin_filtrar_valor(monkeypatch, bad_secret):
    monkeypatch.setenv("SECRET_KEY", bad_secret)
    monkeypatch.setenv("DATABASE_URL", VALID_DB_URL)

    with pytest.raises(RuntimeError) as exc_info:
        create_app(ProductionConfig)

    msg = str(exc_info.value)
    assert "SECRET_KEY" in msg
    if bad_secret.strip():
        assert bad_secret not in msg


@pytest.mark.parametrize(
    "bad_db",
    [
        "",
        "   ",
        "no-es-una-url",
        "sqlite:///local.db",
        "mysql://user:secreto_db_123@host:3306/db",
        "postgresql://user:secreto_db_123@:5432/loteria?sslmode=verify-full",
        "postgresql://user:secreto_db_123@db.example.com:5432/",
        "postgresql+asyncpg://user:secreto_db_123@db.example.com:5432/loteria?sslmode=verify-full",
        "postgresql://user:secreto_db_123@db1.example.com,db2.example.com:5432/loteria?sslmode=verify-full",
        "postgresql://user:secreto_db_123@db.example.com:5432/loteria?sslmode=verify-full&host=evil.example",
        "postgresql://user:secreto_db_123@db.example.com:5432/loteria?sslmode=verify-full&hostaddr=127.0.0.1",
        "postgresql://user:secreto_db_123@db.example.com:5432/loteria?sslmode=verify-full&port=5433",
        "postgresql://user:secreto_db_123@db.example.com:5432/loteria?sslmode=verify-full&dbname=otra",
        "postgresql://user:secreto_db_123@db.example.com:5432/loteria?sslmode=verify-full&service=prod",
        "postgresql://user:secreto_db_123@db.example.com:5432/loteria?sslmode=verify-full&sslmode=disable",
    ],
)
def test_production_rechaza_database_url_ausente_o_invalida_sin_filtrar_credenciales(
    monkeypatch, bad_db
):
    monkeypatch.setenv("SECRET_KEY", VALID_SECRET)
    monkeypatch.delenv("ALLOW_INSECURE_LOCAL_DB", raising=False)
    if bad_db:
        monkeypatch.setenv("DATABASE_URL", bad_db)
    else:
        monkeypatch.delenv("DATABASE_URL", raising=False)

    tb_text = ""
    with pytest.raises(RuntimeError) as exc_info:
        try:
            create_app(ProductionConfig)
        except RuntimeError:
            tb_text = traceback.format_exc()
            raise

    msg = str(exc_info.value)
    assert "DATABASE_URL" in msg
    assert "secreto_db_123" not in msg
    assert "secreto_db_123" not in tb_text
    assert exc_info.value.__cause__ is None


@pytest.mark.parametrize(
    "weak_tls_url",
    [
        "postgresql+psycopg2://user:secreto_tls@db.example.com:5432/loteria",
        "postgresql+psycopg2://user:secreto_tls@db.example.com:5432/loteria?sslmode=disable",
        "postgresql+psycopg2://user:secreto_tls@db.example.com:5432/loteria?sslmode=prefer",
        "postgresql+psycopg2://user:secreto_tls@db.example.com:5432/loteria?sslmode=require",
    ],
)
def test_production_exige_tls_verify_full_para_postgres_remoto(monkeypatch, weak_tls_url):
    monkeypatch.setenv("SECRET_KEY", VALID_SECRET)
    monkeypatch.setenv("DATABASE_URL", weak_tls_url)
    monkeypatch.delenv("ALLOW_INSECURE_LOCAL_DB", raising=False)

    with pytest.raises(RuntimeError) as exc_info:
        create_app(ProductionConfig)

    msg = str(exc_info.value)
    assert "verify-full" in msg
    assert "secreto_tls" not in msg


def test_production_excepcion_docker_local_restringida(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("SECRET_KEY", VALID_SECRET)
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+psycopg2://user:localpass@db:5432/loteria_test",
    )
    monkeypatch.setenv("ALLOW_INSECURE_LOCAL_DB", "1")

    app = create_app()
    assert app.config["SQLALCHEMY_DATABASE_URI"] == (
        "postgresql+psycopg2://user:localpass@db:5432/loteria_test"
    )

    # La excepción NO aplica a hosts remotos.
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+psycopg2://user:remotepass@db.example.com:5432/loteria?sslmode=require",
    )
    with pytest.raises(RuntimeError) as exc_info:
        create_app()
    assert "verify-full" in str(exc_info.value)
    assert "remotepass" not in str(exc_info.value)


def test_production_configura_cookies_seguras_y_desactiva_debug_y_testing(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("FLASK_DEBUG", "1")
    monkeypatch.setenv("SECRET_KEY", VALID_SECRET)
    monkeypatch.setenv("DATABASE_URL", VALID_DB_URL)

    app = create_app()

    assert app.config["DEBUG"] is False
    assert app.config["TESTING"] is False
    assert app.config["SESSION_COOKIE_SECURE"] is True
    assert app.config["SESSION_COOKIE_HTTPONLY"] is True
    assert app.config["SESSION_COOKIE_SAMESITE"] == "Lax"
    assert app.config["SECRET_KEY"] == VALID_SECRET
    assert app.config["SQLALCHEMY_DATABASE_URI"] == VALID_DB_URL


def test_production_normaliza_esquema_postgres_preservando_tls(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("SECRET_KEY", VALID_SECRET)
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgres://u:p@remote.db.example:5432/loteria?sslmode=verify-full",
    )

    app = create_app()

    assert app.config["SQLALCHEMY_DATABASE_URI"] == (
        "postgresql+psycopg2://u:p@remote.db.example:5432/loteria?sslmode=verify-full"
    )


def test_compatibilidad_desarrollo_y_pruebas(monkeypatch):
    monkeypatch.delenv("APP_ENV", raising=False)
    assert get_config() is DevelopmentConfig

    monkeypatch.setenv("APP_ENV", "testing")
    assert get_config() is TestingConfig

    class DevWithDB(DevelopmentConfig):
        SQLALCHEMY_DATABASE_URI = VALID_DB_URL

    app_dev = create_app(DevWithDB)
    assert app_dev.config["TESTING"] is False
    assert app_dev.config["SESSION_COOKIE_SECURE"] is False
    assert app_dev.config["SESSION_COOKIE_HTTPONLY"] is True
    assert app_dev.config["SESSION_COOKIE_SAMESITE"] == "Lax"

    test_db_url = (
        "postgresql+psycopg2://test_user:test_password@db:5432/loteria_test"
    )
    monkeypatch.setenv("TEST_DATABASE_URL", test_db_url)

    app_test = create_app(TestingConfig)
    assert app_test.config["TESTING"] is True
    assert app_test.config["DEBUG"] is False
    assert app_test.config["SQLALCHEMY_DATABASE_URI"] == test_db_url


def test_app_env_invalido_falla_claramente(monkeypatch):
    monkeypatch.setenv("APP_ENV", "staging-desconocido")
    with pytest.raises(RuntimeError):
        get_config()


def test_testing_config_no_usa_database_url_como_respaldo(monkeypatch):
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", VALID_DB_URL)

    assert TestingConfig.SQLALCHEMY_DATABASE_URI is None
    with pytest.raises(RuntimeError, match="SQLALCHEMY_DATABASE_URI"):
        create_app(TestingConfig)

    with pytest.raises(RuntimeError):
        validate_test_database_url(None, VALID_DB_URL)


def test_proteccion_pruebas_destructivas_rechaza_coincidencia_y_destinos_no_autorizados():
    # Rechaza coincidencia exacta o equivalente (localhost vs 127.0.0.1, puerto implícito 5432)
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        validate_test_database_url(
            "postgresql://u:p@127.0.0.1:5432/loteria_test",
            "postgresql+psycopg2://u:p@localhost/loteria_test",
        )

    # Rechaza bases no desechables (ej. loteria_dev, loteria, postgres)
    for bad_name in ("loteria_dev", "loteria", "postgres"):
        with pytest.raises(RuntimeError, match="desechable"):
            validate_test_database_url(
                f"postgresql://u:p@localhost:5432/{bad_name}",
                "postgresql://u:p@localhost:5432/otra_db",
            )

    # Rechaza host remoto sin excepción posible
    with pytest.raises(RuntimeError, match="local o de CI"):
        validate_test_database_url(
            "postgresql://u:p@db.example.com:5432/loteria_test",
            "postgresql://u:p@localhost:5432/loteria_dev",
        )

    # Rechaza parámetros de consulta que sobrescriben destino o duplicados
    for bad_query in (
        "host=db",
        "hostaddr=127.0.0.1",
        "port=5432",
        "dbname=loteria_dev",
        "service=dev",
        "sslmode=verify-full&sslmode=disable",
    ):
        with pytest.raises(RuntimeError):
            validate_test_database_url(
                f"postgresql://u:fake_secret_pw@localhost:5432/loteria_test?{bad_query}",
                None,
            )

    # Rechaza variables ambientales de libpq que pueden redirigir pruebas destructivas
    for libpq_var in ("PGHOST", "PGHOSTADDR", "PGPORT", "PGDATABASE", "PGSERVICE"):
        with pytest.raises(RuntimeError, match="libpq"):
            validate_test_database_url(
                "postgresql://u:p@localhost:5432/loteria_test",
                None,
                env={libpq_var: "otro_destino"},
            )

    # Acepta destinos locales y de CI válidos
    assert (
        validate_test_database_url(
            "postgres://u:p@postgres:5432/loteria_test",
            "postgresql://u:p@db:5432/loteria_dev",
            env={},
        )
        == "postgresql+psycopg2://u:p@postgres:5432/loteria_test"
    )
    assert (
        validate_test_database_url(
            "postgresql://u:p@localhost:5432/test_ci",
            None,
            env={},
        )
        == "postgresql+psycopg2://u:p@localhost:5432/test_ci"
    )


def test_production_acepta_parametros_tls_y_certificados_permitidos(monkeypatch):
    from sqlalchemy.engine import make_url

    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("SECRET_KEY", VALID_SECRET)
    dsn = (
        "postgresql+psycopg2://u:fake_pw@db.example.com:5432/loteria"
        "?sslmode=verify-full&sslrootcert=/etc/ssl/certs/ca.pem&application_name=loteria&connect_timeout=5"
    )
    monkeypatch.setenv("DATABASE_URL", dsn)

    app = create_app()
    parsed = make_url(app.config["SQLALCHEMY_DATABASE_URI"])
    assert parsed.query["sslmode"] == "verify-full"
    assert parsed.query["sslrootcert"] == "/etc/ssl/certs/ca.pem"
    assert parsed.query["application_name"] == "loteria"
    assert parsed.query["connect_timeout"] == "5"


def test_parse_postgres_url_no_filtra_credenciales_en_traceback():
    secret_token = "fake_" + "secret_pw"
    malformed_dsn = f"postgresql://u:{secret_token}@[malformed"
    tb_text = ""
    with pytest.raises(RuntimeError) as exc_info:
        try:
            parse_postgres_url(malformed_dsn, context="prueba")
        except RuntimeError:
            tb_text = traceback.format_exc()
            raise

    assert exc_info.value.__cause__ is None
    assert secret_token not in str(exc_info.value)
    assert secret_token not in tb_text
