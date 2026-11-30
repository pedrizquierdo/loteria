# Guía de Despliegue a Producción (Independiente del Proveedor)

Este documento describe la arquitectura, configuración, construcción, validación y operación de **Lotería Mexicana** en producción mediante contenedor OCI/Docker estándar, sin acoplamiento a un proveedor cloud específico.

---

## 1. Arquitectura de producción

```text
Cliente (HTTPS)
   │
   ▼
Proxy Inverso / Load Balancer (terminación TLS, pendiente de proveedor)
   │  HTTP interno
   ▼
Contenedor App (Dockerfile target: prod, usuario appuser uid 1000)
   ├── Gunicorn (PID 1, gthread, 2 workers × 4 threads por defecto)
   ├── Flask Application Factory (app.create_app -> ProductionConfig)
   └── Logs a stdout / stderr
   │
   ▼  PostgreSQL + TLS (sslmode=verify-full)
PostgreSQL 16 (base administrada o dedicada)
```

- **Imagen multi-etapa (`Dockerfile`)**:
  - `base`: Python 3.12 slim + dependencias de producción (`requirements.txt`, incluye `gunicorn==27.0.1`).
  - `dev`: agrega `requirements-dev.txt` (`pytest`) y ejecuta `python run.py` (usada por `docker-compose.yml` con `target: dev`).
  - `prod` (etapa final por defecto): sin `pytest`, sin servidor de desarrollo Flask, sin `.env` ni secretos en la imagen, ejecutando como usuario sin privilegios (`appuser`, UID 1000) con Gunicorn.

---

## 2. Variables de entorno requeridas

| Variable | Obligatoria | Valor por defecto (en imagen `prod`) | Descripción |
|---|---|---|---|
| `APP_ENV` | Sí | `production` | Selecciona `ProductionConfig`. Rechaza arranque si falta configuración crítica. |
| `SECRET_KEY` | Sí | *(ninguno)* | Clave criptográfica de sesión Flask. Debe tener al menos **32 caracteres** no triviales. Generar con: `python -c "import secrets; print(secrets.token_hex(32))"` |
| `DATABASE_URL` | Sí | *(ninguno)* | DSN PostgreSQL (`postgresql+psycopg2://...`, `postgresql://...` o `postgres://...`) validado con el parser de SQLAlchemy (`host` y `database` obligatorios). **Exigencia en BD remota:** debe incluir `?sslmode=verify-full` para verificar certificado e identidad del host. |
| `ALLOW_INSECURE_LOCAL_DB` | No | `0` | Excepción explícita y restringida únicamente para validación Docker local (`localhost`, `127.0.0.1`, `::1`, `db`) cuando el contenedor PostgreSQL local no usa TLS. Nunca aplica a hosts remotos. |
| `PORT` | No | `5000` | Puerto TCP donde escucha Gunicorn (`0.0.0.0:$PORT`). |
| `GUNICORN_WORKERS` | No | `2` | Número de procesos worker de Gunicorn. |
| `GUNICORN_THREADS` | No | `4` | Número de hilos por worker (`worker-class gthread`). |

Reglas de seguridad aplicadas en `ProductionConfig`:
- `DEBUG = False` y `TESTING = False` forzados (ignora `FLASK_DEBUG`).
- `SESSION_COOKIE_SECURE = True`, `SESSION_COOKIE_HTTPONLY = True`, `SESSION_COOKIE_SAMESITE = "Lax"`.
- Falla al arrancar (`RuntimeError`) si `SECRET_KEY` o `DATABASE_URL` faltan, usan valores de ejemplo o no pasan el parser de SQLAlchemy, **sin imprimir secretos ni credenciales** en el mensaje ni en el traceback (`from None`).
- Exige `sslmode=verify-full` para PostgreSQL remoto y no deshabilita TLS silenciosamente en ningún entorno.
- Impide discrepancias entre el destino validado y el efectivo: rechaza múltiples hosts, parámetros duplicados y cualquier parámetro de consulta fuera de la lista blanca (`sslmode`, `sslrootcert`, `sslcert`, `sslkey`, `sslcrl`, `sslcrldir`, `sslsni`, `application_name`, `connect_timeout`, `channel_binding`), bloqueando sobrescrituras como `host`, `hostaddr`, `port`, `dbname` o `service`.

---

## 3. Construcción y arranque de la imagen

Construcción de la imagen de producción (target `prod` por defecto):

```bash
docker build -t loteria-app:v1.0.0 .
```

Arranque de ejemplo (inyectando variables en tiempo de ejecución, nunca dentro de la imagen):

```bash
docker run -d \
  --name loteria-prod \
  -p 127.0.0.1:8080:8080 \
  -e PORT=8080 \
  -e SECRET_KEY="<clave-aleatoria-32+-caracteres>" \
  -e DATABASE_URL="postgresql+psycopg2://<usuario>:<password>@<host>:5432/<db>?sslmode=verify-full" \
  loteria-app:v1.0.0
```

> El entorno de desarrollo (`docker compose up --build`) sigue usando `target: dev` definido en `docker-compose.yml` y no se ve afectado.

---

## 4. Inicialización de PostgreSQL

Los comandos de inicialización son **idempotentes** y pueden ejecutarse antes de conmutar tráfico o como paso previo de despliegue:

```bash
flask --app run init-db
flask --app run seed-cards
```

Dentro del contenedor de producción:

```bash
docker exec <nombre-contenedor> flask --app run init-db
docker exec <nombre-contenedor> flask --app run seed-cards
```

- `init-db` crea las 7 tablas si faltan (`users`, `cards`, `games`, `boards`, `board_cards`, `called_cards`, `winners`) sin borrar datos existentes.
- `seed-cards` inserta o sincroniza las 54 cartas tradicionales de la lotería.

---

## 5. Healthcheck

- **Endpoint**: `GET /health`
- **Respuesta saludable (`200 OK`)**: `{"status": "ok", "database": "ok"}` (ejecuta `SELECT 1` contra PostgreSQL).
- **Respuesta degradada (`503 Service Unavailable`)**: `{"status": "degraded", "database": "error: <ClaseExcepcion>"}`.
- El `Dockerfile` (etapa `prod`) incluye un `HEALTHCHECK` nativo que consulta `http://127.0.0.1:${PORT}/health` cada 30 segundos.

---

## 6. Parámetros de Gunicorn

Configuración inicial conservadora definida en `Dockerfile`:

- `--bind 0.0.0.0:${PORT:-5000}`
- `--workers ${GUNICORN_WORKERS:-2}`
- `--threads ${GUNICORN_THREADS:-4}`
- `--worker-class gthread`
- `--access-logfile -` y `--error-logfile -` (logs estructurados hacia `stdout` y `stderr`)
- `--graceful-timeout 30` y `--timeout 60`
- Lanzado con `exec gunicorn ... run:app` para que Gunicorn sea PID 1 y reciba `SIGTERM` directamente para apagado ordenado.

### Límites de conexiones PostgreSQL

- `ProductionConfig` fija `SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True, "pool_size": 5, "max_overflow": 5}`.
- Cada worker puede abrir hasta `pool_size + max_overflow = 10` conexiones.
- Con `GUNICORN_WORKERS=2`, una réplica del contenedor consume como máximo **20 conexiones** simultáneas (`workers × 10`). Ajustar `max_connections` del proveedor o el número de workers/réplicas acorde a este límite.

### Pruebas y `TEST_DATABASE_URL` (desarrollo y CI/CD)

- `tests/conftest.py` y `TestingConfig` exigen `TEST_DATABASE_URL` de forma explícita y **no** hacen fallback a `DATABASE_URL`, evitando ejecutar `TRUNCATE` sobre bases de desarrollo o producción.
- Además se valida que:
  - `APP_ENV` no sea `production` ni `prod`.
  - `TEST_DATABASE_URL` no coincida en host, puerto y nombre de base de datos con `DATABASE_URL`.
  - El nombre de la base sea un destino desechable autorizado (`loteria_test`, `test_*`, `*_test` o `*-test`) en host local/CI (`localhost`, `127.0.0.1`, `::1`, `db`, `postgres`, `postgresql`), sin excepciones remotas.
  - No existan variables ambientales de `libpq` (`PGHOST`, `PGHOSTADDR`, `PGPORT`, `PGDATABASE`, `PGSERVICE`, `PGSERVICEFILE`, `PGPASSFILE`, `PGOPTIONS`) ni parámetros de consulta que redirijan el destino efectivo.
- **Coordinación con CI/CD:** los workflows de pruebas (GitHub Actions) deben instalar `requirements-dev.txt`, definir `APP_ENV=testing` y proveer `TEST_DATABASE_URL` apuntando al servicio PostgreSQL desechable de CI (por ejemplo `postgresql+psycopg2://postgres:postgres@localhost:5432/loteria_test`).

---

## 7. Procedimiento de validación local

Para validar la imagen de producción localmente sin tocar el entorno de desarrollo (`loteria_dev`, puerto `5501`):

1. Construir la imagen:
   ```bash
   docker build -t loteria-prod-validate:local .
   ```
2. Verificar usuario sin privilegios y ausencia de secretos/`pytest` en la imagen:
   ```bash
   docker run --rm --entrypoint sh loteria-prod-validate:local -c "id; test ! -f /app/.env && echo OK"
   ```
3. Levantar un contenedor temporal conectado a la red local de Docker, limitado a `127.0.0.1` en un puerto distinto (ej. `5599`), apuntando a la base exclusiva de pruebas `loteria_test` y habilitando la excepción explícita local `ALLOW_INSECURE_LOCAL_DB=1`:
   ```bash
   docker run -d --name loteria-prod-validate-tmp \
     --network <red-docker-compose> \
     -p 127.0.0.1:5599:5599 \
     -e PORT=5599 \
     -e SECRET_KEY="<clave-temporal-valida>" \
     -e ALLOW_INSECURE_LOCAL_DB=1 \
     -e DATABASE_URL="postgresql+psycopg2://<user>:<pass>@db:5432/loteria_test" \
     loteria-prod-validate:local
   ```
4. Inicializar `loteria_test` de forma idempotente y consultar `/health`:
   ```bash
   docker exec loteria-prod-validate-tmp flask --app run init-db
   docker exec loteria-prod-validate-tmp flask --app run seed-cards
   curl -i http://127.0.0.1:5599/health
   ```
5. Eliminar el contenedor temporal al finalizar:
   ```bash
   docker rm -f loteria-prod-validate-tmp
   ```

---

## 8. Consideraciones pendientes de HTTPS y proxy

- `SESSION_COOKIE_SECURE = True` exige que el navegador reciba las respuestas a través de **HTTPS**. En pruebas HTTP locales contra `127.0.0.1`, el navegador no enviará la cookie de sesión; esto es esperado y no debe desactivarse en producción.
- La aplicación **no confía por defecto** en encabezados `X-Forwarded-For`, `X-Forwarded-Proto` ni `X-Forwarded-Host` (`ProxyFix` no está habilitado).
- Cuando se defina el proveedor cloud y su topología de proxy/balanceador, se deberá evaluar agregar `werkzeug.middleware.proxy_fix.ProxyFix` con el conteo exacto de saltos confiables (`x_for`, `x_proto`, `x_host`).

---

## 9. Riesgos conocidos (pendientes de coordinación)

Durante la revisión de despliegue se identificaron riesgos funcionales existentes que **no se modificaron** en esta fase y deben coordinarse con el responsable del producto/seguridad antes de exposición pública abierta:

1. **Acceso rápido por apodo sin contraseña (`/salas/*`)**:
   - En `app/salas.py`, los usuarios creados mediante apodo rápido (`_obtener_o_crear_usuario`) no requieren contraseña. Cualquier persona que conozca un apodo ya usado en una sala sin cuenta registrada puede reutilizar esa identidad.
2. **Registro público con rol `profesor`**:
   - En `app/routes/auth.py` (`/auth/registro` y `/api/auth/register`), cualquier usuario puede registrarse eligiendo `role="profesor"` sin código de invitación, aprobación administrativa ni verificación.
3. **Protección de operaciones web (CSRF y rate limiting)**:
   - No hay tokens CSRF explícitos en formularios HTML ni endpoints autenticados por cookie de sesión (aunque `SESSION_COOKIE_SAMESITE="Lax"` mitiga parcialmente envíos cross-site).
   - No existe limitación de tasa (rate limiting) en endpoints de autenticación, registro o creación de salas.

---

## 10. Compatibilidad con futuros proveedores cloud

La imagen cumple con los principios 12-factor y es desplegable sin cambios de código en:
- Contenedores administrados (Cloud Run, Fly.io, Render, Railway, ECS/Fargate, Azure Container Apps).
- Orquestadores Kubernetes / Docker Swarm.
- VPS con Docker + proxy inverso (Caddy, Nginx, Traefik) con terminación TLS.

Requisitos del proveedor: inyectar variables de entorno, proveer PostgreSQL 16 accesible (idealmente con TLS) y exponer HTTPS hacia el usuario final.

---

## 11. Base para despliegue y rollback por imagen versionada

- Publicar cada release con etiqueta inmutable (ej. `v1.0.0` o SHA de commit `sha-abcdef1`), evitando depender únicamente de `latest`.
- **Flujo de despliegue**:
  1. Construir y etiquetar imagen versionada.
  2. Ejecutar `init-db` y `seed-cards` (idempotentes).
  3. Desplegar nueva versión y esperar `GET /health` -> `200 OK`.
  4. Conmutar tráfico hacia la nueva revisión.
- **Rollback**:
  - Apuntar el servicio o balanceador nuevamente al tag/digest de la imagen anterior y verificar `GET /health` -> `200 OK`.
