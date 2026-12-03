# Evidencias de integracion y despliegue

## Version base validada

Commit: 769d79fa0588f9e98907605f4c03f83e56314fcf

## Pull Requests integrados

| PR | Alcance | Merge commit |
|---|---|---|
| #22 | Infraestructura de produccion | 49d4e16 |
| #19 | Tablero del alumno | ecc1fd5 |
| #20 | Pantalla del profesor | 3690dd8 |
| #23 | CI con GitHub Actions | 5d3da4d |
| #21 | Smoke test del frontend | 769d79f |

## Validacion de CI

- Pruebas unitarias: 489/489 PASS.
- Tiempo de pytest: 42.12 segundos.
- Smoke test HTTP: PASS.
- PostgreSQL 16 aislado.
- Pipeline integrado y obligatorio.

Evidencia:
https://github.com/pedrizquierdo/loteria/actions/runs/47038388407

## Imagen de produccion

- Docker target prod: PASS.
- Stage verificado: PASS.
- 54 cartas y recursos frontend comprobados.
- Gunicorn 27.0.1.
- Usuario sin privilegios.
- Pytest ausente.
- Healthcheck configurado.

## Protecciones de main

- Ruleset activo.
- Pull Request obligatorio.
- Aprobacion independiente.
- Invalidacion de aprobaciones antiguas.
- Rama actualizada obligatoria.
- Pruebas unitarias y smoke obligatorios.
- Force push y eliminacion prohibidos.

## Validacion del bloqueo temporal de CD

El CD fue omitido correctamente mientras
CD_PRODUCTION_ENABLED permanecia sin configurar.

Evidencia:
https://github.com/pedrizquierdo/loteria/actions/runs/47038616973

## Demostracion controlada

Este cambio es exclusivamente documental.

Permite demostrar un despliegue automatico
y un rollback mediante git revert sin alterar
funcionalidades, esquema ni datos del juego.

## Pendientes

- Activacion autorizada del CD.
- Despliegue automatico en Railway.
- Validacion HTTPS y partida real.
- Rollback controlado.
- Registro de evidencias finales en un Issue.
