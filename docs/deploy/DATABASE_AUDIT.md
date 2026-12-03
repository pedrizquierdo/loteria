# Identidad y migración de base de datos

El hotfix responde a LOTERIA-DB-REVIEW-02. La versión mayor documentada en producción es PostgreSQL 16.

| Área | Contrato |
|---|---|
| Tokens de usuario | `session_token` tiene un DEFAULT criptográfico de PostgreSQL, unicidad y `NOT NULL`. Si el esquema anterior carece de DEFAULT, se generan tokens nuevos para todas esas sesiones. |
| Cuentas | PostgreSQL calcula el nombre canónico con los mismos separadores de espacios que Python. El login prioriza el nombre exacto y responde `409` si la coincidencia aproximada es ambigua. Cada grupo histórico tiene una fila que reserva el nombre canónico. Las demás mantienen nombre exacto, contraseña, rol y relaciones. La migración avisa con IDs. |
| Invitados | Un trigger clasifica incluso altas del binario anterior por el marcador de contraseña temporal. El apodo visible es independiente del usuario interno. Si un registro nuevo reclama la clave exacta de un invitado histórico, se libera esa clave técnica en la misma transacción y se preservan su ID, apodo y relaciones. |
| Salas | Solo una cuenta autenticada de profesor puede crear y controlar salas. Se permiten apodos homónimos fuera de la misma sala. Se verifica el acceso vigente antes de aplicar el control de homónimos. |
| Tableros | Cada instancia tiene un UUID público inmutable y un token privado generado por separado. El primero separa las marcas locales. El segundo autoriza la reconexión mediante la cookie firmada, que recuerda los últimos 20 accesos. El token privado queda fuera de HTML y JSON. |
| Integridad | La migración adquiere un bloqueo transaccional antes de inspeccionar el esquema. Los duplicados de orden o ganador abortan con IDs y conteos. La verificación comprueba tipos, defaults, nulabilidad, índices y triggers requeridos. |

## Transición de datos y sesiones

La versión nueva usa un nombre y dominio de firma distintos para la cookie. Las cuentas registradas deben autenticarse nuevamente. Los invitados históricos conservan tableros y victorias. Sus apodos, semillas e IDs previos no acreditan propiedad para emitir una credencial nueva. Dejar terminar las partidas antes de migrar. En una sala nueva, los invitados pueden volver a unirse con su apodo. Las partidas de profesores temporales quedan en el historial y carecen de un titular autenticado que pueda operarlas. Las victorias históricas que ya compartían un ID permanecen agrupadas. Cualquier reasignación requiere evidencia de propiedad y autorización aparte.

Los avisos de colisiones canónicas y homónimos históricos en una sala informan sobre datos conservados. Para los duplicados que impiden crear los índices, revisar cada partida con evidencia y repetir el ensayo tras cualquier corrección autorizada.

## Artefacto de recuperación

Construir mediante `docker build --target recovery` a partir del mismo commit protegido que el objetivo `prod`. Ambos usan la misma aplicación y las mismas dependencias fijadas. Al arrancar, `recovery` ejecuta `flask --app run verify-db --require-cards` en una transacción de solo lectura y abre el puerto de Gunicorn solo si la verificación pasa. Arrancarlo por su digest verificado, con el comando de entrada de la imagen y con el pre-deploy de escritura excluido. El artefacto arranca sobre el esquema completo de HOTFIX-03 con las 54 cartas cargadas.

El binario `dff99f9` puede escribir sobre el esquema migrado y permite crear salas sin un profesor autenticado. `52c7f16` aplica autorización de profesor y usa la identidad y las sesiones anteriores a HOTFIX-03. Ambos quedan fuera del conjunto de recuperación pública. El objetivo `recovery` comparte el código de aplicación de `prod`. Si ambos reproducen el fallo, mantener el servicio en mantenimiento y aplicar una corrección hacia adelante sobre el esquema migrado.

## Orden de despliegue

1. Construir y ensayar `prod` y `recovery` en PostgreSQL 16. Conservar ambos por digest inmutable. Antes de iniciar el CD, confirmar que el operador puede arrancar el digest de recuperación conservando su verificación y sin ejecutar el pre-deploy de escritura.
2. Dejar terminar las partidas, poner el servicio en mantenimiento y excluir escritores y despliegues concurrentes. Tomar un respaldo y probar su restauración aislada.
3. Ejecutar el pre-deploy de `prod` en orden, `flask --app run init-db` seguido de `flask --app run seed-cards`. La migración y el seed se confirman por separado. Ejecutar `verify-db --require-cards` y comprobar el despliegue esperado, `/health`, la autorización de profesor y la unión y victoria de invitados antes de reabrir.
4. Detener el despliegue si falla un respaldo, la migración, el seed, la verificación del esquema o cartas, la identificación del artefacto, el healthcheck o una comprobación de autorización. Si falla el DDL, comprobar su reversión. Si el esquema ya se confirmó y falla el seed, completar el catálogo sin tráfico antes de intentar el arranque protegido.

## Recuperación y regreso a producción

1. Mantener el mantenimiento, drenar la instancia fallida y arrancar el digest de `recovery` sobre la misma base migrada. Conservar los tokens de base y la clave y el dominio de firma vigentes si la base es la misma y la firma sigue siendo confiable. Las cookies antiguas o con tokens obsoletos siguen rechazadas.
2. Validar identidad del despliegue, esquema y cartas, `/health`, registro, login, control de sala y la unión y victoria de un invitado. Comprobar que un navegador ajeno no consigue una sala, cuenta ni tablero por otra identidad. Si pasa, reabrir tráfico. Para regresar a `prod`, volver a drenar, arrancar el digest corregido sobre la misma base, repetir las verificaciones y reabrir.
3. Un revert de Git cambia el código y deja PostgreSQL en el esquema aplicado. Si se necesita restaurar datos, conservar el destino fallido y restaurar en un destino aislado. Comparar y reconciliar las escrituras posteriores al respaldo. Una restauración puede recuperar tokens antiguos, por lo que se debe renovar la firma de sesiones bajo control operativo y exigir nueva autenticación y unión antes de reabrir. Si la copia contiene el esquema anterior, migrarla y cargar las cartas en aislamiento antes de iniciar cualquier artefacto protegido.
