"""Simulador de carga y concurrencia para Lotería Mexicana.

Reproduce sesiones reales de 1 profesor y N estudiantes contra HTTPS local
respetando las reglas y contratos reales de la aplicación.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import math
import random
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    import httpx
except ImportError:  # pragma: no cover - permite pruebas unitarias sin httpx
    httpx = None  # type: ignore[assignment]


@dataclass
class RequestRecord:
    """Registro individual de una solicitud HTTP."""

    phase: str
    endpoint: str
    method: str
    status_code: int
    latency_ms: float
    error: str = ""
    expected_validation: bool = False


@dataclass
class ResourceSample:
    """Muestra puntual de recursos de contenedores y PostgreSQL."""

    timestamp: float
    app_cpu_pct: float
    app_mem_mib: float
    db_cpu_pct: float
    db_mem_mib: float
    pg_connections: int


def check_winning_row(board_cards: list[dict[str, Any]], called_ids: set[int]) -> list[int] | None:
    """Devuelve los 4 IDs de la primera fila completa en un tablero 4x4, o None."""
    if len(board_cards) != 16:
        return None
    ordered = sorted(board_cards, key=lambda c: c["position"])
    for row_idx in range(4):
        row = ordered[row_idx * 4 : (row_idx + 1) * 4]
        ids = [c["id"] for c in row]
        if all(card_id in called_ids for card_id in ids):
            return ids
    return None


def percentile(sorted_values: list[float], pct: float) -> float:
    """Calcula percentil lineal sobre una lista ya ordenada."""
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    k = (len(sorted_values) - 1) * (pct / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_values[int(k)]
    return sorted_values[f] * (c - k) + sorted_values[c] * (k - f)


def summarize_latencies(latencies: list[float]) -> dict[str, float]:
    """Calcula media, P50, P95, P99 y máxima en milisegundos."""
    if not latencies:
        return {"mean_ms": 0.0, "p50_ms": 0.0, "p95_ms": 0.0, "p99_ms": 0.0, "max_ms": 0.0}
    s = sorted(latencies)
    return {
        "mean_ms": round(sum(s) / len(s), 2),
        "p50_ms": round(percentile(s, 50), 2),
        "p95_ms": round(percentile(s, 95), 2),
        "p99_ms": round(percentile(s, 99), 2),
        "max_ms": round(s[-1], 2),
    }


def _parse_mem_mib(mem_str: str) -> float:
    """Convierte cadenas como '84.5MiB / 31.5GiB' a MiB."""
    used = mem_str.split("/")[0].strip()
    if used.endswith("GiB"):
        return float(used[:-3].strip()) * 1024.0
    if used.endswith("MiB"):
        return float(used[:-3].strip())
    if used.endswith("KiB"):
        return float(used[:-3].strip()) / 1024.0
    if used.endswith("B"):
        return float(used[:-1].strip()) / (1024.0 * 1024.0)
    return 0.0


def _parse_cpu_pct(cpu_str: str) -> float:
    return float(cpu_str.strip().rstrip("%") or 0.0)


def get_container_restart_count(container_name: str) -> int:
    """Obtiene el contador de reinicios de un contenedor Docker."""
    out = subprocess.check_output(
        ["docker", "inspect", "--format", "{{.RestartCount}}", container_name],
        text=True,
        timeout=5,
    ).strip()
    return int(out)


def sample_docker_and_pg(
    app_container: str,
    db_container: str,
    db_user: str,
    db_name: str,
) -> ResourceSample:
    """Toma una muestra puntual de docker stats y pg_stat_activity."""
    stats_out = subprocess.check_output(
        [
            "docker",
            "stats",
            "--no-stream",
            "--format",
            "{{.Name}}|{{.CPUPerc}}|{{.MemUsage}}",
            app_container,
            db_container,
        ],
        text=True,
        timeout=10,
    )
    app_cpu = app_mem = db_cpu = db_mem = 0.0
    for line in stats_out.strip().splitlines():
        parts = line.split("|")
        if len(parts) != 3:
            continue
        name, cpu_s, mem_s = parts
        if name == app_container:
            app_cpu = _parse_cpu_pct(cpu_s)
            app_mem = _parse_mem_mib(mem_s)
        elif name == db_container:
            db_cpu = _parse_cpu_pct(cpu_s)
            db_mem = _parse_mem_mib(mem_s)

    pg_out = subprocess.check_output(
        [
            "docker",
            "exec",
            db_container,
            "psql",
            "-U",
            db_user,
            "-d",
            db_name,
            "-tAc",
            f"SELECT count(*) FROM pg_stat_activity WHERE datname = '{db_name}';",
        ],
        text=True,
        timeout=5,
    ).strip()
    return ResourceSample(
        timestamp=time.time(),
        app_cpu_pct=app_cpu,
        app_mem_mib=app_mem,
        db_cpu_pct=db_cpu,
        db_mem_mib=db_mem,
        pg_connections=int(pg_out or 0),
    )


async def timed_request(
    client: httpx.AsyncClient,
    records: list[RequestRecord],
    *,
    phase: str,
    endpoint_label: str,
    method: str,
    path: str,
    json_body: dict[str, Any] | None = None,
    expected_statuses: tuple[int, ...] = (200,),
) -> httpx.Response | None:
    """Ejecuta una solicitud HTTP y registra latencia, código y errores."""
    t0 = time.perf_counter()
    try:
        resp = await client.request(method, path, json=json_body)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        is_expected = resp.status_code in expected_statuses
        err = "" if is_expected else f"unexpected_http_{resp.status_code}"
        records.append(
            RequestRecord(
                phase=phase,
                endpoint=endpoint_label,
                method=method,
                status_code=resp.status_code,
                latency_ms=elapsed_ms,
                error=err,
                expected_validation=False,
            )
        )
        return resp
    except httpx.TimeoutException as exc:
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        records.append(
            RequestRecord(
                phase=phase,
                endpoint=endpoint_label,
                method=method,
                status_code=0,
                latency_ms=elapsed_ms,
                error=f"timeout:{type(exc).__name__}",
            )
        )
        return None
    except httpx.HTTPError as exc:
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        records.append(
            RequestRecord(
                phase=phase,
                endpoint=endpoint_label,
                method=method,
                status_code=0,
                latency_ms=elapsed_ms,
                error=f"http_error:{type(exc).__name__}",
            )
        )
        return None


async def run_warmup(base_url: str, ca_cert: str, records: list[RequestRecord]) -> None:
    """Calentamiento previo separado de las métricas principales."""
    limits = httpx.Limits(max_keepalive_connections=4, max_connections=8)
    async with httpx.AsyncClient(
        base_url=base_url, verify=ca_cert, timeout=10.0, limits=limits
    ) as client:
        for _ in range(3):
            await timed_request(
                client,
                records,
                phase="warmup",
                endpoint_label="/health",
                method="GET",
                path="/health",
            )


async def run_single_game(
    *,
    prof_client: httpx.AsyncClient,
    player_clients: list[httpx.AsyncClient],
    records: list[RequestRecord],
    inconsistencies: list[str],
    card_interval_s: float,
    poll_interval_s: float,
    do_burst: bool,
) -> dict[str, Any]:
    """Ejecuta una partida completa (crear, unir, iniciar, cantar, reclamar, confirmar)."""
    # 1. Profesor crea sala y actualiza ajustes
    create_resp = await timed_request(
        prof_client,
        records,
        phase="main",
        endpoint_label="POST /api/games",
        method="POST",
        path="/api/games",
        json_body={"figure": "fila", "difficulty": "normal", "mode": "manual"},
        expected_statuses=(201,),
    )
    if create_resp is None or create_resp.status_code != 201:
        inconsistencies.append("failed_create_game")
        return {"ok": False}

    code = create_resp.json()["code"]
    await timed_request(
        prof_client,
        records,
        phase="main",
        endpoint_label="POST /api/games/{code}/settings",
        method="POST",
        path=f"/api/games/{code}/settings",
        json_body={"figure": "fila", "difficulty": "normal", "mode": "manual"},
        expected_statuses=(200,),
    )

    # 2. Jugadores se unen en paralelo
    async def join_player(client: httpx.AsyncClient) -> list[dict[str, Any]] | None:
        r = await timed_request(
            client,
            records,
            phase="main",
            endpoint_label="POST /api/games/{code}/join",
            method="POST",
            path=f"/api/games/{code}/join",
            expected_statuses=(200, 201),
        )
        if r is None or r.status_code not in (200, 201):
            inconsistencies.append("join_failed")
            return None
        data = r.json()
        cards = data.get("cards", [])
        if len(cards) != 16 or len({c["id"] for c in cards}) != 16:
            inconsistencies.append(f"invalid_board_cards_{len(cards)}")
        return cards

    boards = await asyncio.gather(*(join_player(c) for c in player_clients))

    # 3. Iniciar partida
    start_resp = await timed_request(
        prof_client,
        records,
        phase="main",
        endpoint_label="POST /api/games/{code}/start",
        method="POST",
        path=f"/api/games/{code}/start",
        expected_statuses=(200,),
    )
    if start_resp is None or start_resp.status_code != 200:
        inconsistencies.append("failed_start_game")
        return {"ok": False}

    # 4. Ráfaga breve de consultas simultáneas
    if do_burst:
        await asyncio.gather(
            *(
                timed_request(
                    c,
                    records,
                    phase="main",
                    endpoint_label="GET /api/games/{code}/state",
                    method="GET",
                    path=f"/api/games/{code}/state",
                )
                for c in [prof_client, *player_clients]
            )
        )

    stop_event = asyncio.Event()
    winner_lock = asyncio.Lock()
    game_result: dict[str, Any] = {"ok": True, "code": code, "winner": None}

    async def player_loop(idx: int, client: httpx.AsyncClient, board: list[dict[str, Any]] | None) -> None:
        if board is None:
            return
        invalid_claim_sent = False
        while not stop_event.is_set():
            await asyncio.sleep(random.uniform(poll_interval_s * 0.85, poll_interval_s * 1.15))
            if stop_event.is_set():
                break
            st_resp = await timed_request(
                client,
                records,
                phase="main",
                endpoint_label="GET /api/games/{code}/state",
                method="GET",
                path=f"/api/games/{code}/state",
            )
            if st_resp is None or st_resp.status_code != 200:
                continue
            st = st_resp.json()
            if st.get("status") == "terminada":
                async with winner_lock:
                    if game_result["winner"] is None:
                        game_result["winner"] = st.get("winner")
                    elif st.get("winner") != game_result["winner"]:
                        inconsistencies.append("winner_mismatch_in_state")
                stop_event.set()
                break

            called_ids = {c["id"] for c in st.get("called_cards", [])}
            # Reclamo inválido intencional una vez por partida (jugador 0)
            if idx == 0 and not invalid_claim_sent and 1 <= len(called_ids) <= 3:
                invalid_claim_sent = True
                inv_resp = await timed_request(
                    client,
                    records,
                    phase="main",
                    endpoint_label="POST /api/games/{code}/claim",
                    method="POST",
                    path=f"/api/games/{code}/claim",
                    json_body={"marcadas": [board[0]["id"]]},
                    expected_statuses=(200, 409),
                )
                if inv_resp is not None and inv_resp.status_code == 200:
                    if inv_resp.json().get("valid") is not False:
                        inconsistencies.append("invalid_claim_accepted")
                    else:
                        records[-1].expected_validation = True

            winning_ids = check_winning_row(board, called_ids)
            if winning_ids is not None:
                claim_resp = await timed_request(
                    client,
                    records,
                    phase="main",
                    endpoint_label="POST /api/games/{code}/claim",
                    method="POST",
                    path=f"/api/games/{code}/claim",
                    json_body={"marcadas": winning_ids},
                    expected_statuses=(200, 409),
                )
                if claim_resp is not None:
                    if claim_resp.status_code == 200 and claim_resp.json().get("valid") is True:
                        async with winner_lock:
                            game_result["winner"] = claim_resp.json().get("winner")
                        stop_event.set()
                        break
                    if claim_resp.status_code == 409:
                        records[-1].expected_validation = True
                        stop_event.set()
                        break

    async def professor_loop() -> None:
        while not stop_event.is_set():
            await asyncio.sleep(card_interval_s)
            if stop_event.is_set():
                break
            nc_resp = await timed_request(
                prof_client,
                records,
                phase="main",
                endpoint_label="POST /api/games/{code}/next-card",
                method="POST",
                path=f"/api/games/{code}/next-card",
                expected_statuses=(200, 409),
            )
            if nc_resp is not None and nc_resp.status_code == 409:
                records[-1].expected_validation = True
                stop_event.set()
                break

            st_resp = await timed_request(
                prof_client,
                records,
                phase="main",
                endpoint_label="GET /api/games/{code}/state",
                method="GET",
                path=f"/api/games/{code}/state",
            )
            if st_resp is not None and st_resp.status_code == 200:
                if st_resp.json().get("status") == "terminada":
                    stop_event.set()
                    break

    await asyncio.gather(
        professor_loop(),
        *(player_loop(i, c, b) for i, (c, b) in enumerate(zip(player_clients, boards))),
    )

    # 5. Confirmación final del resultado por profesor y jugadores
    final_states = await asyncio.gather(
        *(
            timed_request(
                c,
                records,
                phase="main",
                endpoint_label="GET /api/games/{code}/state",
                method="GET",
                path=f"/api/games/{code}/state",
            )
            for c in [prof_client, *player_clients]
        )
    )
    winners_seen = set()
    for r in final_states:
        if r is not None and r.status_code == 200:
            data = r.json()
            if data.get("status") != "terminada":
                inconsistencies.append("game_not_terminada_at_end")
            w = data.get("winner")
            if w:
                winners_seen.add(w.get("username"))
    if len(winners_seen) != 1:
        inconsistencies.append(f"inconsistent_final_winners_{winners_seen}")

    return game_result


async def run_scenario(
    *,
    scenario_name: str,
    num_players: int,
    duration_seconds: float,
    base_url: str,
    ca_cert: str,
    app_container: str,
    db_container: str,
    db_user: str,
    db_name: str,
    output_dir: Path,
    card_interval_s: float = 1.2,
    poll_interval_s: float = 2.0,
) -> dict[str, Any]:
    """Ejecuta un escenario completo de benchmark con monitoreo y reporte."""
    output_dir.mkdir(parents=True, exist_ok=True)
    records: list[RequestRecord] = []
    samples: list[ResourceSample] = []
    inconsistencies: list[str] = []

    restarts_before_app = get_container_restart_count(app_container)
    restarts_before_db = get_container_restart_count(db_container)

    # Calentamiento
    await run_warmup(base_url, ca_cert, records)

    run_id = uuid.uuid4().hex[:8]
    limits = httpx.Limits(max_keepalive_connections=2, max_connections=4)
    prof_client = httpx.AsyncClient(base_url=base_url, verify=ca_cert, timeout=10.0, limits=limits)
    player_clients = [
        httpx.AsyncClient(base_url=base_url, verify=ca_cert, timeout=10.0, limits=limits)
        for _ in range(num_players)
    ]

    stop_monitor = asyncio.Event()

    async def monitor_loop() -> None:
        while not stop_monitor.is_set():
            try:
                sample = await asyncio.to_thread(
                    sample_docker_and_pg, app_container, db_container, db_user, db_name
                )
                samples.append(sample)
            except Exception as exc:
                inconsistencies.append(f"monitor_error:{type(exc).__name__}")
            try:
                await asyncio.wait_for(stop_monitor.wait(), timeout=3.0)
            except asyncio.TimeoutError:
                pass

    t_start = time.monotonic()
    monitor_task = asyncio.create_task(monitor_loop())
    games_completed = 0

    try:
        # Autenticación del profesor y jugadores (verifica cookies Secure sobre HTTPS)
        prof_user = f"prof_{scenario_name}_{run_id}"
        r_prof = await timed_request(
            prof_client,
            records,
            phase="main",
            endpoint_label="POST /api/auth/register",
            method="POST",
            path="/api/auth/register",
            json_body={"username": prof_user, "password": "bench_password_123", "role": "profesor"},
            expected_statuses=(201,),
        )
        if r_prof is None or r_prof.status_code != 201:
            inconsistencies.append("prof_register_failed")
        await timed_request(
            prof_client,
            records,
            phase="main",
            endpoint_label="GET /api/auth/me",
            method="GET",
            path="/api/auth/me",
        )

        async def register_player(i: int, client: httpx.AsyncClient) -> None:
            uname = f"est_{scenario_name}_{run_id}_{i}"
            r = await timed_request(
                client,
                records,
                phase="main",
                endpoint_label="POST /api/auth/register",
                method="POST",
                path="/api/auth/register",
                json_body={"username": uname, "password": "bench_password_123", "role": "jugador"},
                expected_statuses=(201,),
            )
            if r is None or r.status_code != 201:
                inconsistencies.append(f"player_register_failed_{i}")

        await asyncio.gather(*(register_player(i, c) for i, c in enumerate(player_clients)))

        # Ejecutar al menos 1 partida completa, y continuar hasta cumplir duration_seconds
        while True:
            await run_single_game(
                prof_client=prof_client,
                player_clients=player_clients,
                records=records,
                inconsistencies=inconsistencies,
                card_interval_s=card_interval_s,
                poll_interval_s=poll_interval_s,
                do_burst=(games_completed == 0),
            )
            games_completed += 1
            if (time.monotonic() - t_start) >= duration_seconds:
                break
    finally:
        stop_monitor.set()
        await monitor_task
        await prof_client.aclose()
        await asyncio.gather(*(c.aclose() for c in player_clients))

    duration_actual = round(time.monotonic() - t_start, 2)
    restarts_after_app = get_container_restart_count(app_container)
    restarts_after_db = get_container_restart_count(db_container)
    restarts_delta = (restarts_after_app - restarts_before_app) + (
        restarts_after_db - restarts_before_db
    )

    main_records = [r for r in records if r.phase == "main"]
    warmup_records = [r for r in records if r.phase == "warmup"]

    latencies = [r.latency_ms for r in main_records]
    stats = summarize_latencies(latencies)
    rps = round(len(main_records) / duration_actual, 2) if duration_actual > 0 else 0.0

    http_codes: dict[str, int] = {}
    by_endpoint: dict[str, list[float]] = {}
    timeouts = 0
    unexpected_errors = 0
    expected_validations = 0
    http_5xx = 0

    for r in main_records:
        code_key = str(r.status_code)
        http_codes[code_key] = http_codes.get(code_key, 0) + 1
        by_endpoint.setdefault(r.endpoint, []).append(r.latency_ms)
        if r.expected_validation:
            expected_validations += 1
        if r.status_code >= 500:
            http_5xx += 1
        if r.error.startswith("timeout:"):
            timeouts += 1
        if r.error:
            unexpected_errors += 1

    endpoint_summary = {ep: summarize_latencies(vals) | {"count": len(vals)} for ep, vals in sorted(by_endpoint.items())}

    app_cpus = [s.app_cpu_pct for s in samples] or [0.0]
    app_mems = [s.app_mem_mib for s in samples] or [0.0]
    db_cpus = [s.db_cpu_pct for s in samples] or [0.0]
    db_mems = [s.db_mem_mib for s in samples] or [0.0]
    pg_conns = [s.pg_connections for s in samples] or [0]

    criteria_passed = (
        http_5xx == 0
        and unexpected_errors == 0
        and stats["p95_ms"] < 500.0
        and stats["p99_ms"] < 1000.0
        and len(inconsistencies) == 0
        and restarts_delta == 0
    )

    summary = {
        "scenario": scenario_name,
        "status": "PASS" if criteria_passed else "FAIL",
        "players": num_players,
        "total_users": num_players + 1,
        "duration_s": duration_actual,
        "games_completed": games_completed,
        "warmup_requests": len(warmup_records),
        "total_requests": len(main_records),
        "rps": rps,
        **stats,
        "http_codes": http_codes,
        "http_5xx": http_5xx,
        "timeouts": timeouts,
        "unexpected_errors": unexpected_errors,
        "expected_validations": expected_validations,
        "app_cpu_avg_pct": round(sum(app_cpus) / len(app_cpus), 2),
        "app_cpu_max_pct": round(max(app_cpus), 2),
        "app_mem_avg_mib": round(sum(app_mems) / len(app_mems), 2),
        "app_mem_max_mib": round(max(app_mems), 2),
        "db_cpu_avg_pct": round(sum(db_cpus) / len(db_cpus), 2),
        "db_cpu_max_pct": round(max(db_cpus), 2),
        "db_mem_avg_mib": round(sum(db_mems) / len(db_mems), 2),
        "db_mem_max_mib": round(max(db_mems), 2),
        "pg_max_connections": max(pg_conns),
        "container_restarts": restarts_delta,
        "inconsistencies": inconsistencies,
        "endpoints": endpoint_summary,
    }

    (output_dir / f"{scenario_name}_summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    with (output_dir / f"{scenario_name}_requests.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["phase", "endpoint", "method", "status_code", "latency_ms", "error", "expected_validation"])
        for r in records:
            w.writerow([r.phase, r.endpoint, r.method, r.status_code, round(r.latency_ms, 2), r.error, r.expected_validation])

    with (output_dir / f"{scenario_name}_resources.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["timestamp", "app_cpu_pct", "app_mem_mib", "db_cpu_pct", "db_mem_mib", "pg_connections"])
        for s in samples:
            w.writerow([round(s.timestamp, 2), s.app_cpu_pct, round(s.app_mem_mib, 2), s.db_cpu_pct, round(s.db_mem_mib, 2), s.pg_connections])

    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Simulador de carga para Lotería Mexicana")
    parser.add_argument("--scenario", required=True)
    parser.add_argument("--players", type=int, required=True)
    parser.add_argument("--duration", type=float, default=0.0)
    parser.add_argument("--base-url", default="https://127.0.0.1:5443")
    parser.add_argument("--ca-cert", required=True)
    parser.add_argument("--app-container", default="loteria_bench_03-app-1")
    parser.add_argument("--db-container", default="loteria_bench_03-db-1")
    parser.add_argument("--db-user", default="bench_user")
    parser.add_argument("--db-name", default="loteria_bench")
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--card-interval", type=float, default=1.2)
    parser.add_argument("--poll-interval", type=float, default=2.0)
    args = parser.parse_args()

    summary = asyncio.run(
        run_scenario(
            scenario_name=args.scenario,
            num_players=args.players,
            duration_seconds=args.duration,
            base_url=args.base_url,
            ca_cert=args.ca_cert,
            app_container=args.app_container,
            db_container=args.db_container,
            db_user=args.db_user,
            db_name=args.db_name,
            output_dir=Path(args.output_dir),
            card_interval_s=args.card_interval,
            poll_interval_s=args.poll_interval,
        )
    )
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
