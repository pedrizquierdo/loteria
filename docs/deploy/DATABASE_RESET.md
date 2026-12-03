# Limpieza administrativa de la base de datos

La limpieza requiere autorización operativa independiente y un ensayo desechable. Se realiza durante una ventana de mantenimiento, fuera del pre-deploy.

1. Registrar el proyecto, rama y endpoint de cómputo esperados en Neon, el nombre de la base y la versión del despliegue. Comparar estos datos con la consola autorizada y la conexión efectiva. Confirmar `current_database()`, `current_user` y la versión por una conexión directa con TLS. Usar una credencial protegida y evitar imprimir el DSN.
2. Mantener bajo control el CD y comprobar que no hay despliegues en vuelo. Cerrar las escrituras públicas, detener workers y tareas, y drenar las conexiones de escritura. Mantener la exclusión desde antes del respaldo hasta después de validar el servicio. `pg_stat_activity` sirve de comprobación adicional. Si hay partidas `en_juego`, esperar a que terminen.
3. Ejecutar `flask --app run verify-db` y comprobar la integridad de las relaciones. Registrar los conteos de las siete tablas, el inventario de cartas y los valores de secuencias.
4. Tomar un respaldo lógico completo con `pg_dump --format=custom --no-owner --no-acl` desde la conexión comprobada. Guardar el dump cifrado, con acceso restringido y checksum. Restaurarlo en una base aislada con `pg_restore --exit-on-error --single-transaction`. Comparar conteos, cartas, relaciones y secuencias, ejecutar `verify-db` y verificar `/health` en la copia. Continuar solo después de una restauración satisfactoria.

## Transacción

Usar un cliente que pare al primer error, por ejemplo `psql -X -v ON_ERROR_STOP=1`. Los bloqueos de tabla refuerzan la exclusión de escritores.

```sql
BEGIN;
SET LOCAL lock_timeout = '10s';
LOCK TABLE users, cards, games, boards, board_cards, called_cards, winners
  IN SHARE ROW EXCLUSIVE MODE;
DO $$
BEGIN
  IF EXISTS (SELECT FROM games WHERE status = 'en_juego') THEN
    RAISE EXCEPTION 'Hay partidas activas';
  END IF;
  IF (SELECT array_agg(id ORDER BY id) FROM cards)
     IS DISTINCT FROM ARRAY(SELECT generate_series(1, 54)) THEN
    RAISE EXCEPTION 'El inventario de cartas no coincide';
  END IF;
END $$;

DELETE FROM winners;
DELETE FROM called_cards;
DELETE FROM board_cards;
DELETE FROM boards;
DELETE FROM games;
DELETE FROM users;

SELECT 'users' AS tabla, count(*) FROM users
UNION ALL SELECT 'cards', count(*) FROM cards
UNION ALL SELECT 'games', count(*) FROM games
UNION ALL SELECT 'boards', count(*) FROM boards
UNION ALL SELECT 'board_cards', count(*) FROM board_cards
UNION ALL SELECT 'called_cards', count(*) FROM called_cards
UNION ALL SELECT 'winners', count(*) FROM winners;

DO $$
BEGIN
  IF EXISTS (SELECT FROM users) OR EXISTS (SELECT FROM games)
     OR EXISTS (SELECT FROM boards) OR EXISTS (SELECT FROM board_cards)
     OR EXISTS (SELECT FROM called_cards) OR EXISTS (SELECT FROM winners)
     OR (SELECT array_agg(id ORDER BY id) FROM cards)
        IS DISTINCT FROM ARRAY(SELECT generate_series(1, 54)) THEN
    RAISE EXCEPTION 'Los conteos quedaron fuera de lo esperado';
  END IF;
END $$;
COMMIT;
```

Conservar las 54 cartas y los valores de secuencia. Antes del `COMMIT`, cualquier error obliga a ejecutar `ROLLBACK` o cerrar la conexión y comprobar que se recuperaron los conteos iniciales.

## Verificación y recuperación

- Después del `COMMIT`, repetir los conteos, comprobar las cartas y secuencias, y ejecutar `verify-db --require-cards`. Los tokens de usuario y tablero nuevos invalidan las cookies de los registros eliminados. El UUID público del tablero aísla las marcas de `localStorage` aunque se reutilicen el código y los IDs numéricos.
- Arrancar el digest autorizado y comprobar su identidad, `/health` y el flujo de negocio. Si falla el arranque de la aplicación con la base limpia y verificada, mantener el tráfico cerrado y usar el objetivo `recovery` del mismo commit, sin pre-deploy de escritura. Si su verificación inicial rechaza el esquema o el catálogo, mantener el mantenimiento. Reabrir tráfico y reanudar el CD solo tras registrar las comprobaciones. [Estrategia de recuperación](DATABASE_AUDIT.md#artefacto-de-recuperación)
- Si falla una comprobación de datos después del `COMMIT`, mantener cerradas las escrituras. Un revert de código conserva la limpieza. Para deshacerla, restaurar el respaldo verificado en un destino aislado autorizado y reconciliar las escrituras posteriores. Si la copia tiene esquema anterior, migrarla y cargar las cartas en aislamiento. Renovar la firma de sesiones antes de reabrir porque la copia puede recuperar tokens antiguos. Verificar que las sesiones previas caducaron y arrancar únicamente un artefacto protegido.
