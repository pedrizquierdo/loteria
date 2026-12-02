# Benchmark de Carga y Concurrencia (`DEPLOY-03`)

Este documento describe la arquitectura, reproducción, resultados y estimación de recursos mínimos para alojar una partida de **Lotería Mexicana** con **1 profesor y ~30 estudiantes** simultáneos.

---

## 1. Arquitectura de benchmark

```text
Simulador Python (httpx AsyncClient, sesiones/cookies independientes)
   │  HTTPS (TLS 1.2/1.3, CA local confiada solo por el cliente)
   ▼
Proxy Nginx temporal (127.0.0.1:5443 -> app:5000, X-Forwarded-Proto: https)
   │  HTTP interno (red Docker aislada)
   ▼
Contenedor App (Dockerfile target: prod, Gunicorn 27.0.1, 2 workers × 4 threads gthread)
   │  PostgreSQL interno
   ▼
PostgreSQL 16 independiente (base desechable, volumen aislado)
```

- **Aislamiento:** proyecto Compose dedicado (`loteria_bench_03`), red bridge privada, volumen propio y puertos restringidos a `127.0.0.1`.
- **Seguridad:** `APP_ENV=production`, `SESSION_COOKIE_SECURE=True`, usuario sin privilegios `appuser` (UID 1000).

---

## 2. Configuración utilizada

- **Aplicación:** `Dockerfile` etapa `prod`, Gunicorn `27.0.1` (`--workers 2 --threads 4 --worker-class gthread`).
- **Base de datos:** PostgreSQL 16 (`pool_size=5`, `max_overflow=5` por worker; máximo teórico 20 conexiones).
- **Host de prueba:** 8 vCPU lógicos, ~32 GiB RAM, Docker Desktop.
- **Criterios de aceptación:**
  - `0` respuestas HTTP `5xx`
  - `0` fallos inesperados de solicitudes
  - Latencia `P95 < 500 ms` y `P99 < 1000 ms`
  - `0` inconsistencias funcionales (tableros de 16 cartas, reclamos válidos/inválidos, ganador único)
  - `0` reinicios de contenedores

---

## 3. Instrucciones de reproducción

> **Dependencia del simulador:** `tools/loadtest/simulator.py` requiere `httpx` en el entorno Python desde donde se ejecuta la carga (por ejemplo `pip install httpx`). Esta dependencia **no** forma parte de `requirements.txt` ni de `requirements-dev.txt` de la aplicación.

1. Generar certificado TLS local (CA + certificado para `localhost` / `127.0.0.1`) en un directorio fuera del repositorio.
2. Definir variables de entorno en un archivo `.env.bench` fuera del repositorio (`BENCH_DB_USER`, `BENCH_DB_PASSWORD`, `BENCH_DB_NAME`, `BENCH_SECRET_KEY`, `BENCH_HTTPS_PORT`, `BENCH_CERTS_DIR`).
3. Levantar el entorno aislado e inicializar tablas y cartas:
   ```bash
   docker compose -p loteria_bench_03 --env-file <ruta/.env.bench> -f tools/loadtest/docker-compose.bench.yml up -d --build
   docker exec loteria_bench_03-app-1 flask --app run init-db
   docker exec loteria_bench_03-app-1 flask --app run seed-cards
   ```
4. Ejecutar un escenario con `tools/loadtest/simulator.py`:
   ```bash
   python tools/loadtest/simulator.py \
     --scenario C_1p_30j_10m \
     --players 30 \
     --duration 600 \
     --ca-cert <ruta/ca.crt> \
     --output-dir <ruta/salida>
   ```
5. Para evaluar el perfil limitado (`1 vCPU`, `512 MiB` RAM):
   ```bash
   docker compose -p loteria_bench_03 --env-file <ruta/.env.bench> \
     -f tools/loadtest/docker-compose.bench.yml \
     -f tools/loadtest/docker-compose.bench.limited.yml up -d app
   ```
6. Al finalizar, detener únicamente el entorno de benchmark:
   ```bash
   docker compose -p loteria_bench_03 --env-file <ruta/.env.bench> -f tools/loadtest/docker-compose.bench.yml down
   ```

---

## 4. Métricas por escenario

| Escenario | Usuarios (Prof+Est) | Duración | Partidas | Solicitudes | RPS | P50 (ms) | P95 (ms) | P99 (ms) | App CPU avg/max (%) | App RAM max (MiB) | DB RAM max (MiB) | PG max conn | Estado |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `A_1p_2j` | 3 (1+2) | 36.24 s | 1 | 131 | 3.61 | 14.00 | 23.46 | 99.50 | 4.06 / 19.53 | 115.00 | 45.68 | 4 | **PASS** |
| `B_1p_10j` | 11 (1+10) | 24.35 s | 1 | 204 | 8.38 | 14.98 | 91.11 | 191.48 | 2.35 / 3.53 | 116.70 | 56.95 | 9 | **PASS** |
| `C_1p_30j_10m` | 31 (1+30) | 627.74 s | 21 | 10,349 | 16.49 | 14.84 | 159.08 | 218.11 | 7.95 / 107.48 | 131.50 | 61.11 | 9 | **PASS** |
| `D_1p_50j` | 51 (1+50) | 18.78 s | 1 | 587 | 31.26 | 14.40 | 485.79 | 753.75 | 137.82 / 498.86 | 119.20 | 61.11 | 9 | **PASS** |
| `E_1p_100j` | 101 (1+100) | 20.15 s | 1 | 1,002 | 49.73 | 99.11 | 1308.65 | 2070.35 | 204.15 / 769.40 | 299.10 | 61.71 | 9 | **FAIL** |
| `C_limited_1p_30j` (1 vCPU / 512 MiB) | 31 (1+30) | 137.55 s | 5 | 2,260 | 16.43 | 14.93 | 194.28 | 1107.46 | 9.44 / 101.66 | 271.10 | 64.61 | 9 | **FAIL (P99)** |

- En **todos** los escenarios (`A`–`E` y `C_limited`): `0` respuestas HTTP `5xx`, `0` timeouts, `0` errores inesperados, `0` inconsistencias funcionales y `0` reinicios de contenedores.
- En `C_limited_1p_30j`, el único incumplimiento fue `P99 = 1107.46 ms` (> 1000 ms) causado exclusivamente por el pico de CPU (`scrypt`) durante el registro simultáneo de 31 cuentas (`POST /api/auth/register` P99 = `3147.59 ms`). Durante el juego sostenido (`GET /api/games/{code}/state`), `P95` fue `130.88 ms` y `P99` fue `155.19 ms`.

---

## 5. Recursos mínimos observados y estimación

- **Capacidad máxima validada bajo criterios estrictos:** **1 profesor + 50 estudiantes** (`D_1p_50j`), con `P95 = 485.79 ms` cerca del umbral de `500 ms`.
- **Escenario objetivo (1 profesor + 30 estudiantes, 10+ min):**
  - **Memoria RAM de aplicación:** pico medido de `131.50 MiB` (sin límite) y `271.10 MiB` (con límite de `512 MiB`). **512 MiB de RAM** ofrece ~47% de margen operativo para `app`.
  - **Memoria RAM de PostgreSQL:** pico medido de `64.61 MiB` y máximo de **9 conexiones** activas.
  - **CPU:** durante el juego sostenido (`GET /state`, `next-card`, `join`, `claim`), `1 vCPU` mantiene `P95 = 194.28 ms` y CPU media de `9.44%`. Sin embargo, si los 30 estudiantes se registran con contraseña al mismo segundo (`scrypt`), `1 vCPU` eleva `P99` a `1107.46 ms`. Se **recomienda** contar con `2 vCPU` (o escalonar registros / usar acceso rápido sin contraseña); nota: el perfil de `2 vCPU` es una recomendación inferida a partir del perfil sin límite (`P99 = 218.11 ms`) y no una configuración limitada específicamente validada en un contenedor aislado a `2 vCPU`.
- **Configuración de Gunicorn:** no se requiere modificar `2 workers × 4 threads` (`gthread`) para 30 estudiantes.

---

## 6. Limitaciones, riesgos y criterios de alojamiento económico

- **No equivalencia directa con cloud:** las pruebas locales sobre loopback no incluyen latencia WAN hacia usuarios ni latencia de red/TLS (`sslmode=verify-full`) hacia un PostgreSQL remoto, ni contención de CPU compartida (*burstable*) o IOPS de discos en la nube.
- **Riesgo de registro simultáneo:** el hashing `scrypt` de `POST /api/auth/register` es intensivo en CPU. En clase real conviene usar acceso rápido (`/salas/unirse`) o escalonar registros.
- **Criterios para elegir alojamiento económico:**
  - **Aplicación:** instancia/contenedor con al menos **512 MiB–1 GiB de RAM** y **1–2 vCPU** (preferible 2 vCPU no estrangulados si habrá registros simultáneos con contraseña).
  - **Base de datos:** PostgreSQL 16 administrado de nivel básico con soporte **TLS (`sslmode=verify-full`)** y al menos **20–25 conexiones** disponibles por réplica.
  - **Red:** proxy inverso o balanceador con terminación HTTPS frente a Gunicorn.
