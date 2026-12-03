import mimetypes

from flask import Flask
from flask.sessions import SecureCookieSessionInterface

from app.db import db
from config import DevelopmentConfig, ProductionConfig, TestingConfig, get_config


class LoteriaSessionInterface(SecureCookieSessionInterface):
    """Separa la firma de sesiones nuevas de las aceptadas por binarios anteriores."""

    salt = "loteria-session-v3"


def create_app(config_class=None):
    """Application factory."""
    if config_class is None:
        config_class = get_config()

    app = Flask(__name__)
    app.config.from_object(config_class)
    app.session_interface = LoteriaSessionInterface()

    if getattr(config_class, "IS_PRODUCTION", False) or (
        isinstance(config_class, type) and issubclass(config_class, ProductionConfig)
    ):
        ProductionConfig.load_from_env(app)
    elif config_class is DevelopmentConfig:
        DevelopmentConfig.load_from_env(app)
    elif config_class is TestingConfig:
        TestingConfig.load_from_env(app)

    db.init_app(app)

    # Importar los modelos los registra en db.metadata para db.create_all().
    from app import models  # noqa: F401
    from app.cli import register_cli

    register_cli(app)

    from app.routes.auth import bp as auth_bp
    from app.routes.game import bp as game_bp
    from app.routes.health import bp as health_bp
    from app.routes.main import bp as main_bp
    from app.routes.panel import bp as panel_bp
    from app.routes.pantalla import bp as pantalla_bp
    from app.routes.ranking import bp as ranking_bp
    from app.routes.salas import bp as salas_bp

    app.register_blueprint(health_bp)
    app.register_blueprint(main_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(game_bp)
    app.register_blueprint(salas_bp)
    app.register_blueprint(panel_bp)
    app.register_blueprint(pantalla_bp)
    app.register_blueprint(ranking_bp)

    mimetypes.add_type("image/webp", ".webp")

    return app
