"""Pantalla grande del profesor para el proyector (SCRUM-20).

Es solo lectura y pública (igual que `GET /api/games/<code>/state`): el
profesor la abre en el proyector y sigue controlando la partida desde su
panel (`/panel/<code>`). Todo el contenido en vivo lo pinta el JavaScript
consultando la API; aquí solo se verifica que la sala exista.
"""

from flask import Blueprint, render_template, url_for

from app.salas import SalaError, buscar_sala

bp = Blueprint("pantalla", __name__, url_prefix="/pantalla")


@bp.get("/<code>")
def proyector(code):
    try:
        partida = buscar_sala(code)
    except SalaError as err:
        return (
            render_template(
                "salas/no_encontrada.html",
                codigo="".join(code.split()).upper(),
                error=err.message,
            ),
            err.status,
        )

    return render_template(
        "pantalla/proyector.html",
        code=partida.code,
        join_path=url_for("salas.unirse"),
        panel_url=url_for("panel.control", code=partida.code),
    )