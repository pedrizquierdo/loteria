"""Comandos de consola: `flask init-db` y `flask seed-cards`."""

import click
from sqlalchemy import inspect, text

from app.db import db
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


def _tablas_existentes():
    return set(inspect(db.engine).get_table_names())


def crear_tablas():
    """Crea las tablas que falten (no borra datos). Devuelve las recién creadas."""
    antes = _tablas_existentes()
    db.create_all()
    return sorted(set(db.metadata.tables) - antes)


def migrar_esquema():
    """Aplica migraciones idempotentes sobre tablas existentes sin borrar datos."""
    inspector = inspect(db.engine)
    tablas = set(inspector.get_table_names())
    cambios = []

    if "users" in tablas:
        cols = {c["name"] for c in inspector.get_columns("users")}
        if "display_name" not in cols:
            db.session.execute(text("ALTER TABLE users ADD COLUMN display_name VARCHAR(80)"))
            cambios.append("users.display_name")
        if "is_guest" not in cols:
            db.session.execute(
                text("ALTER TABLE users ADD COLUMN is_guest BOOLEAN NOT NULL DEFAULT false")
            )
            db.session.execute(
                text(
                    "UPDATE users SET is_guest = true, display_name = COALESCE(display_name, username) "
                    "WHERE password_hash LIKE '!%'"
                )
            )
            cambios.append("users.is_guest")
        if "session_token" not in cols:
            db.session.execute(text("ALTER TABLE users ADD COLUMN session_token VARCHAR(32)"))
            db.session.execute(
                text(
                    "UPDATE users SET session_token = md5(random()::text || clock_timestamp()::text || id::text) "
                    "WHERE session_token IS NULL"
                )
            )
            db.session.execute(text("ALTER TABLE users ALTER COLUMN session_token SET NOT NULL"))
            cambios.append("users.session_token")

    if "called_cards" in tablas:
        uniques = {c["name"] for c in inspector.get_unique_constraints("called_cards")}
        indexes = {i["name"] for i in inspector.get_indexes("called_cards")}
        if "uq_called_cards_game_order" not in uniques and "uq_called_cards_game_order" not in indexes:
            dup = db.session.execute(
                text(
                    'SELECT 1 FROM called_cards GROUP BY game_id, "order" HAVING COUNT(*) > 1 LIMIT 1'
                )
            ).first()
            if dup is None:
                db.session.execute(
                    text(
                        'CREATE UNIQUE INDEX IF NOT EXISTS uq_called_cards_game_order '
                        'ON called_cards (game_id, "order")'
                    )
                )
                cambios.append("called_cards.uq_called_cards_game_order")

    if "winners" in tablas:
        uniques = {c["name"] for c in inspector.get_unique_constraints("winners")}
        indexes = {i["name"] for i in inspector.get_indexes("winners")}
        if "uq_winners_game" not in uniques and "uq_winners_game" not in indexes:
            dup = db.session.execute(
                text("SELECT 1 FROM winners GROUP BY game_id HAVING COUNT(*) > 1 LIMIT 1")
            ).first()
            if dup is None:
                db.session.execute(
                    text("CREATE UNIQUE INDEX IF NOT EXISTS uq_winners_game ON winners (game_id)")
                )
                cambios.append("winners.uq_winners_game")

    db.session.commit()
    return cambios


@click.command("init-db")
def init_db():
    """Crea las tablas de la base de datos y aplica migraciones idempotentes."""
    creadas = crear_tablas()
    migradas = migrar_esquema()
    if creadas:
        click.echo(f"Tablas creadas ({len(creadas)}): {', '.join(creadas)}")
    if migradas:
        click.echo(f"Migraciones aplicadas ({len(migradas)}): {', '.join(migradas)}")
    if not creadas and not migradas:
        click.echo("Todas las tablas y columnas ya estaban actualizadas.")


@click.command("migrate-db")
def migrate_db():
    """Aplica migraciones idempotentes sobre una base existente."""
    migradas = migrar_esquema()
    if migradas:
        click.echo(f"Migraciones aplicadas ({len(migradas)}): {', '.join(migradas)}")
    else:
        click.echo("No había migraciones pendientes.")


@click.command("seed-cards")
def seed_cards():
    """Carga las 54 cartas (idempotente). Crea las tablas si faltan."""
    if not set(db.metadata.tables) <= _tablas_existentes():
        creadas = crear_tablas()
        click.echo(
            f"Aviso: faltaban tablas y se crearon ({', '.join(creadas)}). "
            "Usa `flask --app run init-db` para crearlas."
        )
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
