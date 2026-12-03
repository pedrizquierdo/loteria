# Procedimiento Administrativo de Limpieza de Base de Datos

> **Advertencia:** Este procedimiento **nunca** debe ejecutarse automáticamente durante un despliegue ni sin autorización expresa. Está diseñado para ejecutarse de forma manual y controlada cuando se requiera limpiar datos operativos conservando la estructura y las 54 cartas.

---

## 1. Verificar destino sin exponer credenciales

Antes de cualquier operación, confirmar host, puerto y nombre de base de datos desde la URL configurada (sin imprimir usuario ni contraseña):

```bash
python -c "import os; from sqlalchemy.engine import make_url; u = make_url(os.environ['DATABASE_URL']); print(f'host={u.host} port={u.port} db={u.database}')"
```

---

## 2. Obtener conteos previos de las 7 tablas

```sql
SELECT 'users' AS tabla, COUNT(*) FROM users
UNION ALL SELECT 'cards', COUNT(*) FROM cards
UNION ALL SELECT 'games', COUNT(*) FROM games
UNION ALL SELECT 'boards', COUNT(*) FROM boards
UNION ALL SELECT 'board_cards', COUNT(*) FROM board_cards
UNION ALL SELECT 'called_cards', COUNT(*) FROM called_cards
UNION ALL SELECT 'winners', COUNT(*) FROM winners;
```

---

## 3. Realizar respaldo recuperable previo

Ejecutar un respaldo lógico completo antes de modificar datos:

```bash
pg_dump --format=custom --no-owner --no-acl "$DATABASE_URL" -f respaldo_pre_limpieza.dump
```

Verificar que el archivo no esté vacío (`pg_restore --list respaldo_pre_limpieza.dump | head`).

---

## 4. Garantizar ausencia de partidas activas y escrituras concurrentes

1. Comprobar que no existan partidas en curso:
   ```sql
   SELECT COUNT(*) AS partidas_activas FROM games WHERE status = 'en_juego';
   ```
   Si `partidas_activas > 0`, **abortar** o esperar a que finalicen.
2. Verificar conexiones activas distintas a la sesión administrativa en `pg_stat_activity`. Si es necesario, pausar temporalmente el servicio de aplicación o activar modo mantenimiento para evitar escrituras concurrentes.

---

## 5. Limpieza transaccional (conservando `cards` y estructura)

Ejecutar dentro de una única transacción, **sin reiniciar secuencias/identificadores innecesariamente** y conservando intactas las 54 cartas (`cards`):

```sql
BEGIN;

DELETE FROM winners;
DELETE FROM called_cards;
DELETE FROM board_cards;
DELETE FROM boards;
DELETE FROM games;
DELETE FROM users;

COMMIT;
```

*(Si alguna verificación falla dentro de la transacción, ejecutar `ROLLBACK;`.)*

---

## 6. Invalidación de sesiones y estados locales anteriores

- **Invalidación automática:** al crearse nuevos usuarios o tableros tras la limpieza, sus nuevos `User.session_token` y `Board.seed` invalidan automáticamente las cookies antiguas de navegadores previos.
- **Invalidación global adicional (opcional):** rotar `SECRET_KEY` en el proveedor si se requiere invalidar de inmediato cualquier cookie firmada anterior.

---

## 7. Verificación posterior y healthcheck

1. Repetir la consulta de conteos de las 7 tablas y confirmar:
   - `cards = 54`
   - `users = 0`, `games = 0`, `boards = 0`, `board_cards = 0`, `called_cards = 0`, `winners = 0`.
2. Verificar el endpoint público de salud:
   ```bash
   curl -fsS https://<dominio-produccion>/health
   ```
   Debe responder HTTP `200` con `{"database":"ok","status":"ok"}`.
