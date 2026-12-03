FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt


# SCRUM-21: copia el código y falla el build si el frontend no entró completo
# (las 54 cartas, el JS/CSS del tablero y de la pantalla del profe, y la
# plantilla del proyector). Un .dockerignore mal puesto se detecta aquí, al
# construir, y no en el salón de clase. Lo usan dev y prod.
FROM base AS verificado

COPY . .

RUN for n in $(seq 1 54); do \
    test -s "app/static/images/cartas/$n.webp" || { echo "Falta la imagen de la carta $n"; exit 1; }; \
    done \
    && for f in js/comun.js js/jugador.js js/pantalla.js css/tablero.css css/pantalla.css css/inicio.css; do \
    test -s "app/static/$f" || { echo "Falta app/static/$f"; exit 1; }; \
    done \
    && test -s app/templates/pantalla/proyector.html || { echo "Falta la plantilla del proyector"; exit 1; }


FROM base AS dev

COPY requirements-dev.txt .
RUN pip install --no-cache-dir -r requirements-dev.txt

COPY --from=verificado /app /app

RUN useradd --create-home --uid 1000 appuser && chown -R appuser:appuser /app
USER appuser

EXPOSE 5000

CMD ["python", "run.py"]


FROM base AS runtime

ENV APP_ENV=production \
    PORT=5000 \
    GUNICORN_WORKERS=2 \
    GUNICORN_THREADS=4

COPY --from=verificado /app /app

RUN useradd --create-home --uid 1000 appuser && chown -R appuser:appuser /app \
    && printf '%s\n' '#!/bin/sh' \
        'exec gunicorn --bind 0.0.0.0:${PORT:-5000} --workers ${GUNICORN_WORKERS:-2} --threads ${GUNICORN_THREADS:-4} --worker-class gthread --access-logfile - --error-logfile - --graceful-timeout 30 --timeout 60 run:app' \
        > /usr/local/bin/loteria-serve \
    && chmod 755 /usr/local/bin/loteria-serve
USER appuser

EXPOSE 5000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", 5000)}/health', timeout=3)"

CMD ["/usr/local/bin/loteria-serve"]

FROM runtime AS recovery
ENTRYPOINT ["sh", "-ec", "flask --app run verify-db --require-cards; exec \"$@\"", "--"]
CMD ["/usr/local/bin/loteria-serve"]

FROM runtime AS prod
