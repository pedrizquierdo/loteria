"""Utilidades de verificación para despliegue CD en Railway.

Usa únicamente la biblioteca estándar de Python para poder ejecutarse en el
runner de GitHub Actions y validarse mediante pruebas focalizadas con mocks.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Callable

FAILURE_STATUSES = frozenset({"FAILED", "CRASHED", "REMOVED", "CANCELLED"})


class DeployError(RuntimeError):
    """Error controlado del pipeline de despliegue."""


def build_deploy_marker(sha: str, run_id: str, run_attempt: str) -> str:
    """Construye un identificador único verificable asociado al SHA y ejecución."""
    return f"gh-cd:{sha}:run-{run_id}-attempt-{run_attempt}"


def check_sha_matches_main(tested_sha: str, main_sha: str) -> None:
    """Rechaza despliegues cuyo SHA probado no coincida con la punta remota de main."""
    if not tested_sha or not main_sha or tested_sha.strip() != main_sha.strip():
        raise DeployError(
            f"SHA obsoleto o inválido: probado={tested_sha!r}, origin/main={main_sha!r}."
        )


def get_remote_main_sha(remote: str = "origin", timeout_s: float = 15.0) -> str:
    """Consulta directamente el SHA remoto actualizado de refs/heads/main."""
    proc = subprocess.run(
        ["git", "ls-remote", remote, "refs/heads/main"],
        capture_output=True,
        text=True,
        timeout=timeout_s,
        check=False,
    )
    if proc.returncode != 0:
        raise DeployError(f"No se pudo consultar el SHA remoto de main (exit {proc.returncode}).")
    for line in proc.stdout.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and parts[1] == "refs/heads/main":
            return parts[0]
    raise DeployError("Respuesta inesperada de git ls-remote para refs/heads/main.")


def parse_railway_up_output(stdout_text: str) -> str | None:
    """Extrae `deploymentId` explícito de la salida JSON/NDJSON de `railway up --json`."""
    ids_found: set[str] = set()
    for raw_line in stdout_text.splitlines():
        line = raw_line.strip()
        if not line or not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        dep_id = obj.get("deploymentId")
        if isinstance(dep_id, str) and dep_id.strip():
            ids_found.add(dep_id.strip())

    if len(ids_found) > 1:
        raise DeployError("Salida ambigua de railway up: múltiples deploymentId detectados.")
    return next(iter(ids_found), None)


def _extract_marker_from_meta(meta: Any) -> str | None:
    if not isinstance(meta, dict):
        return None
    for key in ("commitMessage", "message", "deployMessage"):
        val = meta.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def resolve_target_deployment_id(
    direct_id: str | None,
    deployments: list[dict[str, Any]],
    marker: str,
    before_ids: set[str],
) -> str | None:
    """Correlaciona el despliegue actual por `deploymentId` directo o marcador exacto.

    - Si `direct_id` está presente: rechaza históricos, duplicados, marcadores
      contrarios o marcadores exactos en otro ID; permite `meta` ausente/`None`
      cuando `direct_id` es nuevo y aparece una sola vez en el listado.
    - Si `direct_id` es None: usa exclusivamente marcador exacto, nuevo y único.
    """
    if direct_id is not None and direct_id in before_ids:
        raise DeployError(
            f"El ID {direct_id} corresponde a un despliegue histórico previo a esta ejecución."
        )

    marker_matches: list[dict[str, Any]] = []
    for dep in deployments:
        dep_id = dep.get("id")
        dep_marker = _extract_marker_from_meta(dep.get("meta"))
        if dep_marker is not None and dep_marker == marker:
            if dep_id in before_ids:
                raise DeployError(
                    f"El marcador {marker} apareció en un despliegue histórico ({dep_id})."
                )
            marker_matches.append(dep)

    if len(marker_matches) > 1:
        raise DeployError(
            f"ID ambiguo: múltiples despliegues ({len(marker_matches)}) coinciden con {marker}."
        )

    if direct_id is not None:
        if len(marker_matches) == 1 and marker_matches[0].get("id") != direct_id:
            raise DeployError(
                f"ID contradictorio: railway up devolvió {direct_id} pero el marcador coincide con "
                f"{marker_matches[0].get('id')}."
            )

        direct_matches = [d for d in deployments if d.get("id") == direct_id]
        if len(direct_matches) > 1:
            raise DeployError(
                f"ID ambiguo: múltiples entradas ({len(direct_matches)}) para {direct_id}."
            )
        if len(direct_matches) == 0:
            # Todavía no visible en `railway deployment list`: seguir polling acotado.
            return None

        dep_marker = _extract_marker_from_meta(direct_matches[0].get("meta"))
        if dep_marker is not None and dep_marker != marker:
            raise DeployError(
                f"Despliegue ajeno con marcador contrario para {direct_id}: {dep_marker!r}."
            )
        return direct_id

    if len(marker_matches) == 1:
        matched_id = marker_matches[0].get("id")
        if not isinstance(matched_id, str) or not matched_id.strip():
            raise DeployError("El despliegue correlacionado no contiene un id válido.")
        id_occurrences = [d for d in deployments if d.get("id") == matched_id]
        if len(id_occurrences) > 1:
            raise DeployError(
                f"ID ambiguo: múltiples entradas ({len(id_occurrences)}) para {matched_id}."
            )
        return matched_id

    # Sin direct_id y sin marcador exacto: seguir esperando o fallar por timeout.
    return None


def poll_deployment_status(
    target_id: str,
    list_fn: Callable[[], list[dict[str, Any]]],
    *,
    max_attempts: int = 60,
    interval_s: float = 10.0,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Consulta exclusivamente el estado del `target_id` fijado hasta SUCCESS o fallo."""
    for attempt in range(1, max_attempts + 1):
        deployments = list_fn()
        matches = [d for d in deployments if d.get("id") == target_id]
        if len(matches) > 1:
            raise DeployError(f"ID ambiguo al consultar estado: {len(matches)} entradas para {target_id}.")
        if len(matches) == 1:
            status = str(matches[0].get("status") or "").upper()
            print(f"Intento {attempt}/{max_attempts} — Despliegue {target_id} estado: {status}")
            if status == "SUCCESS":
                return matches[0]
            if status in FAILURE_STATUSES:
                raise DeployError(f"El despliegue {target_id} falló con estado {status}.")
        else:
            print(f"Intento {attempt}/{max_attempts} — Esperando visibilidad de {target_id}...")

        if attempt < max_attempts:
            sleep_fn(interval_s)

    raise DeployError(f"Timeout esperando confirmación SUCCESS para el despliegue {target_id}.")


def default_fetch_health(url: str, timeout_s: float = 10.0) -> tuple[int, dict[str, str], str]:
    """Consulta HTTPS GET /health sin suprimir errores TLS."""
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        headers = {k.lower(): v for k, v in resp.headers.items()}
        return resp.status, headers, resp.read().decode("utf-8", errors="replace")


def verify_https_health(
    health_url: str,
    *,
    expected_deployment_id: str,
    deployment_confirmed: bool,
    fetch_fn: Callable[[str], tuple[int, dict[str, str], str]] = default_fetch_health,
    max_attempts: int = 12,
    interval_s: float = 5.0,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Verifica /health por HTTPS exigiendo el X-Deployment-Id del despliegue confirmado."""
    if not deployment_confirmed:
        raise DeployError(
            "No se puede aceptar /health sin confirmar previamente el éxito del nuevo despliegue."
        )
    if not expected_deployment_id or not expected_deployment_id.strip():
        raise DeployError("Se requiere expected_deployment_id para validar /health.")

    for attempt in range(1, max_attempts + 1):
        try:
            status_code, headers, body = fetch_fn(health_url)
            norm_headers = {k.lower(): v for k, v in headers.items()}
            resp_deploy_id = (norm_headers.get("x-deployment-id") or "").strip()
            if status_code == 200 and resp_deploy_id == expected_deployment_id:
                payload = json.loads(body)
                if payload.get("status") == "ok" and payload.get("database") == "ok":
                    print(
                        f"Healthcheck HTTPS verificado ({attempt}/{max_attempts}) "
                        f"para despliegue {expected_deployment_id}: {body}"
                    )
                    return payload
            elif status_code == 200:
                print(
                    f"Intento {attempt}/{max_attempts} — /health respondió 200 pero con "
                    f"X-Deployment-Id={resp_deploy_id!r} (esperado {expected_deployment_id!r})."
                )
        except (urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError, OSError):
            pass

        if attempt < max_attempts:
            sleep_fn(interval_s)

    raise DeployError(
        f"Healthcheck HTTPS no confirmó el despliegue {expected_deployment_id}."
    )


def build_railway_scope_args(
    service: str,
    environment: str,
    project_id: str = "",
) -> list[str]:
    """Construye argumentos explícitos compatibles con `railway up` y `railway deployment list`."""
    args = ["--service", service, "--environment", environment]
    if project_id.strip():
        args.extend(["--project", project_id.strip()])
    return args


def _run_railway_json(args: list[str], timeout_s: float = 30.0) -> Any:
    proc = subprocess.run(
        ["railway", *args],
        capture_output=True,
        text=True,
        timeout=timeout_s,
        check=False,
    )
    if proc.returncode != 0:
        raise DeployError(f"Comando railway {' '.join(args[:2])} falló (exit {proc.returncode}).")
    return json.loads(proc.stdout)


def main() -> int:
    token = (os.environ.get("RAILWAY_TOKEN") or "").strip()
    if not token:
        print("::error::Falta configurar secrets.RAILWAY_TOKEN en el entorno production.", file=sys.stderr)
        return 1

    tested_sha = os.environ["TESTED_SHA"]
    run_id = os.environ["GITHUB_RUN_ID"]
    run_attempt = os.environ["GITHUB_RUN_ATTEMPT"]
    service = os.environ.get("RAILWAY_SERVICE", "loteria")
    environment = os.environ.get("RAILWAY_ENVIRONMENT", "production")
    project_id = (os.environ.get("RAILWAY_PROJECT_ID") or "").strip()
    health_url = os.environ["HEALTH_URL"]

    scope_args = build_railway_scope_args(service, environment, project_id)

    def list_deployments() -> list[dict[str, Any]]:
        data = _run_railway_json(
            ["deployment", "list", *scope_args, "--json", "--limit", "20"],
            timeout_s=30.0,
        )
        if not isinstance(data, list):
            raise DeployError("Respuesta inesperada de railway deployment list --json.")
        return data

    # Re-verificar SHA remoto actualizado inmediatamente antes de railway up
    remote_main_sha = get_remote_main_sha("origin", timeout_s=15.0)
    check_sha_matches_main(tested_sha, remote_main_sha)

    before_deployments = list_deployments()
    before_ids = {str(d.get("id")) for d in before_deployments if d.get("id")}

    marker = build_deploy_marker(tested_sha, run_id, run_attempt)
    up_proc = subprocess.run(
        ["railway", "up", *scope_args, "--message", marker, "--detach", "--yes", "--json"],
        capture_output=True,
        text=True,
        timeout=180.0,
        check=False,
    )
    if up_proc.returncode != 0:
        print(f"::error::railway up falló con código {up_proc.returncode}.", file=sys.stderr)
        return 1

    direct_id = parse_railway_up_output(up_proc.stdout)
    target_id: str | None = None
    for attempt in range(1, 13):
        current = list_deployments()
        target_id = resolve_target_deployment_id(direct_id, current, marker, before_ids)
        if target_id is not None:
            break
        print(f"Esperando correlación inequívoca de despliegue ({attempt}/12)...")
        time.sleep(5)

    if target_id is None:
        raise DeployError("No se pudo correlacionar inequívocamente el despliegue iniciado.")

    print(f"Despliegue fijado inequívocamente: {target_id} (marcador {marker})")
    poll_deployment_status(target_id, list_deployments, max_attempts=60, interval_s=10.0)
    verify_https_health(
        health_url,
        expected_deployment_id=target_id,
        deployment_confirmed=True,
        fetch_fn=default_fetch_health,
        max_attempts=12,
        interval_s=5.0,
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (DeployError, subprocess.TimeoutExpired) as exc:
        print(f"::error::{exc}", file=sys.stderr)
        sys.exit(1)
