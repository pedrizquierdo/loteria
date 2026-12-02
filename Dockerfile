FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .

# El build falla si el frontend no entró completo a la imagen (las 54 cartas,
# el JS y el CSS del tablero y de la pantalla del profe). Así un .dockerignore
# mal puesto se detecta al construir y no en el salón de clase.
RUN for n in $(seq 1 54); do \
    test -s "app/static/images/cartas/$n.webp" || { echo "Falta la imagen de la carta $n"; exit 1; }; \
    done \
    && for f in js/comun.js js/jugador.js js/pantalla.js css/tablero.css css/pantalla.css css/inicio.css; do \
    test -s "app/static/$f" || { echo "Falta app/static/$f"; exit 1; }; \
    done

RUN useradd --create-home --uid 1000 appuser && chown -R appuser /app
USER appuser

EXPOSE 5000

CMD ["python", "run.py"]