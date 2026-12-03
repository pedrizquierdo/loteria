# Auditoría y Corrección de Identidad y Base de Datos (`LOTERIA-DB-HOTFIX-01`)

## 1. Incidente reproducido

Al intentar crear una sala en `/salas/crear`, el flujo anterior permitía enviar un nombre arbitrario sin sesión autenticada y buscaba un registro en `users` por `username`. Si ese nombre ya pertenecía a una cuenta registrada con contraseña (como `"Pedro"`), el sistema respondía `401` exigiendo iniciar sesión; si no existía, creaba un profesor sin contraseña (`!temporal-sin-password`) que después no podía operar `/panel/*` (el cual exige sesión real con `user_id`).

---

## 2. Hallazgos confirmados y correcciones

| Código | Hallazgo | Estado | Corrección implementada |
|---|---|---|---|
| **BD-01** | Invitados y cuentas registradas compartían `username` único en `users`. | **Confirmado** | Separación de identidad interna (`inv_<CODE>_<hex>`, `is_guest=True`) y nombre visible (`display_name`). Los invitados ya no reservan nombres de cuentas reales. |
| **BD-02** | Un profesor invitado podía crear una sala sin acceder luego al panel autenticado. | **Confirmado** | `/salas/crear` (`GET`/`POST`) exige sesión autenticada de `profesor` y usa `usuario_sesion` como `host_id` (sin aceptar nombre arbitrario por formulario). |
| **BD-03** | Invitados homónimos en salas distintas compartían `User.id` y sumaban victorias en el ranking. | **Confirmado** | Cada invitado en una sala recibe su propio registro aislado (`is_guest=True`), evitando colisión de tableros o mezcla en `winners` y `/ranking`. |
| **BD-04** | Nombres con diferencias de mayúsculas o espacios múltiples se trataban como distintos. | **Confirmado** | `normalizar_username` y `normalizar_nombre` colapsan espacios redundantes; registro, login y validación anti-suplantación comparan de forma insensible a mayúsculas (`func.lower`) sobre cuentas registradas (`is_guest=False`), sin fusionar registros existentes automáticamente. |
| **BD-05** | Cookies antiguas conservaban `user_id` o `board_id` válidos tras una limpieza/reutilización de IDs. | **Confirmado** | `User.session_token` (aleatorio de 128 bits validado en `usuario_actual()`) y `tableros_invitado_tokens` (validado contra `Board.seed` en `puede_usar_tablero()`). |
| **BD-06** | Faltaba unicidad de orden de cartas cantadas y de ganador único por partida en BD. | **Confirmado** | Agregadas restricciones `uq_called_cards_game_order` en `called_cards` y `uq_winners_game` en `winners`, más manejo de `IntegrityError` (`409`) en reclamos simultáneos. |
| **BD-07** | `flask init-db` (`db.create_all()`) no migraba columnas o índices nuevos en tablas existentes. | **Confirmado** | Implementado `migrar_esquema()` idempotente en `app/cli.py` (invocado en `init-db` y expuesto como `flask migrate-db`). |

---

## 3. Cambios de esquema y migración

- **Tabla `users`:** nuevas columnas `display_name VARCHAR(80) NULL`, `is_guest BOOLEAN NOT NULL DEFAULT false`, `session_token VARCHAR(32) NOT NULL`.
- **Tabla `called_cards`:** índice/restricción única `uq_called_cards_game_order (game_id, order)`.
- **Tabla `winners`:** índice/restricción única `uq_winners_game (game_id)`.
- **Migración idempotente:** `flask --app run init-db` / `flask --app run migrate-db` inspeccionan el esquema actual y aplican solo los cambios faltantes sin borrar datos existentes.

---

## 4. Cambio de contrato intencional

- `GET /salas/crear` sin sesión redirige a `/auth/login?next=/salas/crear`.
- `POST /salas/crear` sin sesión responde `401` y con rol `jugador` responde `403`.
- El acceso rápido sin contraseña se conserva exclusivamente para alumnos invitados en `/salas/unirse`.

---

## 5. Riesgos pendientes

- Aunque `session_token` y `Board.seed` invalidan cookies obsoletas tras limpiar registros, rotar `SECRET_KEY` sigue siendo recomendable si se desea invalidar criptográficamente todas las cookies firmadas previas.
