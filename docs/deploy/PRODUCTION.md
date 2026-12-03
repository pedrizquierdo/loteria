# Guía de Despliegue a Producción (Railway Free + Neon Free)

Este documento describe la arquitectura oficial autorizada, configuración, CI/CD, pre-deploy, operación y rollback de **Lotería Mexicana** en producción.

---

## 1. Arquitectura de producción autorizada

```text
Cliente (HTTPS)
   │
   ▼
Railway Edge Proxy (terminación TLS, https://loteria-production-21fd2f4c.up.railway.app)
   │  HTTP interno
   ▼
Contenedor App en Railway Free (Dockerfile target: prod, usuario appuser uid 1000)
   ├── Gunicorn (PID 1, gthread, 2 workers × 4 threads por defecto)
   ├── Flask Application Factory (app.create_app -> ProductionConfig)
   └── Healthcheck: GET /health
   │
   ▼  PostgreSQL 16 + TLS (sslmode=verify-full)
Neon Free (PostgreSQL 16 administrado)
```

### Justificación técnica y económica
- **Decisión de proveedores:** el profesor confirmó que AWS y Azure eran opciones sugeridas, no obligatorias, y autorizó **Railway Free** y **Neon Free** para aprovechar sus recursos gratuitos, reducir el consumo de créditos y evitar gastos.
- **Objetivo económico:** costo cero como objetivo operativo, no como garantía ilimitada ante crecimiento de uso o agotamiento de cuotas.
- **Separación de responsabilidades y persistencia independiente:** PostgreSQL administrado (**Neon**) en producción y PostgreSQL en **Docker** para desarrollo y pruebas locales, aislando datos reales de pruebas destructivas.
- **Estado comprobado vs. pendiente:** el despliegue inicial, las 7 tablas, las 54 cartas, el `/health` público y la desactivación del autodeploy directo de Railway ya fueron comprobados. En la primera ejecución real (`CI 47046974025` `SUCCESS`, `CD 47047169931` `FAILURE`), Railway completó el despliegue (`ACTIVE`, `successful`) y `/health` HTTPS devolvió `200` con `X-Deployment-Id` coincidente, pero el paso de verificación del CD falló por un falso negativo al recibir `meta=None` en `railway deployment list --json` (corregido para aceptar `deploymentId` explícito de `railway up` cuando `meta` es `None`/ausente). El **CD completo en verde y el rollback todavía no han sido demostrados** en ejecución real (`CD_PRODUCTION_ENABLED=false`).
- **Respaldo por benchmark (`DEPLOY-03`):** en carga sostenida con 1 profesor y 30 estudiantes, la aplicación consumió como máximo `131.50 MiB` sin límite (`271.10 MiB` con límite de `512 MiB`) y `9` conexiones PostgreSQL.
- **Seguridad:** Railway provee terminación HTTPS automática (`SESSION_COOKIE_SECURE = True`), mientras que Neon soporta `sslmode=verify-full`, `channel_binding=require` y `sslrootcert=/etc/ssl/certs/ca-certificates.crt`.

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

## 10. Despliegue en Railway + Neon, CI/CD y Rollback

### 10.1 Configuración real del servicio en Railway (sin credenciales)
- **Servicio y entorno:** proyecto en Railway con servicio `loteria` en entorno `production`, construido desde `Dockerfile` (etapa `prod`) y dominio público `https://loteria-production-21fd2f4c.up.railway.app`.
- **Variables de entorno en Railway (`loteria` / `production`):**
  - `APP_ENV=production`
  - `PORT=5000`
  - `ALLOW_INSECURE_LOCAL_DB=0`
  - `GUNICORN_WORKERS=2`
  - `GUNICORN_THREADS=4`
  - `SECRET_KEY` *(privada, 32+ caracteres)*
  - `DATABASE_URL` *(privada de Neon con `?sslmode=verify-full&channel_binding=require&sslrootcert=/etc/ssl/certs/ca-certificates.crt`)*
- **Ajustes de despliegue en Railway:**
  - **Healthcheck Path:** `/health` (Timeout: `300` segundos).
  - **Pre-deploy Command:** `/bin/sh -c "flask --app run init-db && flask --app run seed-cards"` (Timeout: `180` segundos).
  - **Custom Start Command:** vacío (usa el `CMD` de la etapa `prod` del `Dockerfile`).
  - **Autodeploy directo:** ya desactivado en Railway para que el despliegue provenga únicamente del CD tras aprobar CI.
- **Protección de `main` en GitHub:** exigir Pull Request, aprobación y checks obligatorios (`Pruebas unitarias` y `Prueba de humo del frontend`, ambos del workflow `CI - Pruebas unitarias`) antes de hacer merge a `main`, sin push directo ni force-push.

### 10.2 Pre-deploy (inicialización de Neon)
La inicialización idempotente de tablas y cartas se ejecuta automáticamente en cada despliegue mediante el **Pre-deploy Command** configurado en Railway:
```sh
/bin/sh -c "flask --app run init-db && flask --app run seed-cards"
```
No se requiere ejecutar `railway run` manualmente desde equipos locales ni acceder a Neon desde el runner de GitHub Actions.

### 10.3 Pipeline CI/CD y `RAILWAY_TOKEN`
- **Flujo:** `.github/workflows/deploy.yml` se activa mediante `workflow_run` únicamente cuando `"CI - Pruebas unitarias"` concluye con `success` (ese workflow incluye las pruebas unitarias y la prueba de humo del frontend, `smoke-frontend.yml`, como jobs obligatorios: si falla cualquiera, no hay despliegue) tras un `push` a `main` en el repositorio original (`sin workflow_dispatch`).
- **Identidad inequívoca del despliegue:** `.github/scripts/railway_cd.py` genera un marcador único `gh-cd:<sha>:run-<GITHUB_RUN_ID>-attempt-<GITHUB_RUN_ATTEMPT>`, ejecuta `railway up --service loteria --environment production --message <marcador> --detach --yes --json`, extrae `deploymentId` explícito de la salida JSON (sin aceptar `id` genérico), correlaciona contra `railway deployment list --json` (permitiendo `meta=None`/ausente cuando el `deploymentId` nuevo es único y no tiene marcador contrario, o usando marcador exacto como fallback), fija exclusivamente ese `deployment.id`, espera a que alcance `SUCCESS` y valida `GET https://loteria-production-21fd2f4c.up.railway.app/health` (`200 OK` con `X-Deployment-Id` exacto, `status=ok` y `database=ok`).
- **Concurrencia y verificación de SHA:**
  - La concurrencia (`group: deploy-production-...`, `cancel-in-progress: false`) está aplicada **al job autorizado `deploy`**, evitando que ejecuciones rechazadas interfieran con despliegues válidos. En el comportamiento por defecto de GitHub Actions (`queue: single`), `cancel-in-progress: false` conserva como máximo **1 ejecución pendiente** (si llega una tercera, reemplaza a la pendiente anterior), por lo que no garantiza conservar todas las ejecuciones pendientes en cola ilimitada.
  - El SHA probado se descarga con `actions/checkout@v4` y se verifica contra `origin/main` antes de instalar la CLI y nuevamente **justo antes** de invocar `railway up`. Limitación: cambios concurrentes en `main` o acciones manuales externas en Railway durante la ventana de subida no pueden bloquearse atómicamente desde el runner.
- **Configurar `RAILWAY_TOKEN` y `RAILWAY_PROJECT_ID` en GitHub:**
  1. En Railway (`production`), generar un **Project Token** limitado al entorno `production`.
  2. En GitHub, ir a **Settings → Environments → `production` → Add environment secret** y crear `RAILWAY_TOKEN`.
  3. *(Recomendado para runners sin vinculación previa)*: definir la variable de entorno/repositorio `RAILWAY_PROJECT_ID` para selección explícita junto con `--service loteria --environment production`.
- **Dependencias pendientes en CI (`ci.yml`):** el workflow `"CI - Pruebas unitarias"` debe ejecutar en `push` a `main`, instalar `requirements-dev.txt` y definir `APP_ENV=testing` junto con `TEST_DATABASE_URL` (separada de `DATABASE_URL`).


**Bloqueo temporal de integracion:**

- El job de CD exige la variable de repositorio
  `CD_PRODUCTION_ENABLED` con valor `true`.
- Si la variable no existe o contiene `false`,
  el job de despliegue se omite.
- Las pruebas unitarias y la prueba de humo ya son condiciones
  obligatorias del CI (`ci.yml` llama a `smoke-frontend.yml`).
  Mantener el CD desactivado hasta verlas en verde en `main`
  y validar el flujo completo.
- La variable no sustituye las verificaciones del CI,
  SHA remoto, deployment ID ni healthcheck.
- No activar antes de validar el CI completo.

### 10.4 Procedimiento de Rollback
Nunca realizar `force-push` a `main` ni desplegar manualmente saltando CI:
1. Abrir un **Issue** documentando el incidente, SHA afectado y evidencia de `/health` o logs.
2. Revertir el cambio según el tipo de merge aplicado en `main`:
   - **Commit normal / Squash / Rebase:**
     ```bash
     git checkout main && git pull
     git checkout -b fix/revert-<sha-corto>
     git revert <sha-del-commit-fallido>
     git push -u origin fix/revert-<sha-corto>
     ```
   - **Merge commit (dos padres):**
     ```bash
     git revert -m 1 <sha-del-merge-commit>
     ```
   - **Advertencia crítica:** `git revert` revierte únicamente el código fuente; **no** revierte automáticamente cambios de esquema o datos en PostgreSQL (Neon), los cuales deben evaluarse y migrarse por separado si aplica.
3. Abrir **Pull Request** hacia `main`, esperar aprobación y `CI - Pruebas unitarias` en verde (pruebas unitarias y prueba de humo).
4. Al hacer merge a `main`, `.github/workflows/deploy.yml` desplegará la versión revertida y verificará `/health` (aún pendiente de demostración en ejecución real).

### 10.5 Limitaciones de los planes gratuitos
- **Railway Free:** cuota mensual limitada de créditos/horas de ejecución y posible suspensión/cold start si se agota el saldo gratuito.
- **Neon Free:** límites de almacenamiento, horas de cómputo y auto-suspensión tras inactividad (puede añadir ~1–2 s de latencia en la primera consulta tras despertar).
- **Nota operativa:** los datos de juego se conservan en Neon; `init-db` y `seed-cards` son idempotentes.
