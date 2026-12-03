"""Pruebas focalizadas con mocks para el guardián de despliegue CD en Railway."""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

_SCRIPT_PATH = Path(__file__).resolve().parent.parent / ".github" / "scripts" / "railway_cd.py"
_SPEC = importlib.util.spec_from_file_location("railway_cd", _SCRIPT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
railway_cd = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(railway_cd)

DeployError = railway_cd.DeployError


def test_despliegue_correcto_correlaciona_fija_id_y_valida_health():
    marker = railway_cd.build_deploy_marker("abc123", "999", "1")
    direct_id = railway_cd.parse_railway_up_output(
        '{"type":"build"}\n{"deploymentId":"dep-new-1","logsUrl":"https://railway.com/logs"}\n'
    )
    assert direct_id == "dep-new-1"

    deployments = [
        {"id": "dep-old-0", "status": "SUCCESS", "meta": {"commitMessage": "gh-cd:old:run-1-attempt-1"}},
        {"id": "dep-new-1", "status": "BUILDING", "meta": {"commitMessage": marker}},
    ]
    target_id = railway_cd.resolve_target_deployment_id(direct_id, deployments, marker, {"dep-old-0"})
    assert target_id == "dep-new-1"

    states = iter(
        [
            [{"id": "dep-new-1", "status": "DEPLOYING"}],
            [{"id": "dep-new-1", "status": "SUCCESS"}],
        ]
    )
    final = railway_cd.poll_deployment_status(
        target_id, lambda: next(states), max_attempts=3, interval_s=0, sleep_fn=lambda _: None
    )
    assert final["id"] == "dep-new-1"
    assert final["status"] == "SUCCESS"

    health = railway_cd.verify_https_health(
        "https://loteria-production-21fd2f4c.up.railway.app/health",
        expected_deployment_id="dep-new-1",
        deployment_confirmed=True,
        fetch_fn=lambda _u: (200, {"X-Deployment-Id": "dep-new-1"}, '{"status":"ok","database":"ok"}'),
        max_attempts=2,
        interval_s=0,
        sleep_fn=lambda _: None,
    )
    assert health == {"status": "ok", "database": "ok"}


def test_id_directo_nuevo_con_meta_null_o_ausente_es_aceptado():
    marker = railway_cd.build_deploy_marker("abc123", "999", "1")
    # Caso real Railway CLI 5.75.0: meta=None
    assert (
        railway_cd.resolve_target_deployment_id(
            "bd707af4-a6d4-4fba-8c12-bcd3c882fe7e",
            [
                {"id": "dep-old-0", "status": "SUCCESS", "meta": None},
                {"id": "bd707af4-a6d4-4fba-8c12-bcd3c882fe7e", "status": "BUILDING", "meta": None},
            ],
            marker,
            before_ids={"dep-old-0"},
        )
        == "bd707af4-a6d4-4fba-8c12-bcd3c882fe7e"
    )
    # Caso meta ausente
    assert (
        railway_cd.resolve_target_deployment_id(
            "dep-new-2",
            [{"id": "dep-new-2", "status": "BUILDING"}],
            marker,
            before_ids={"dep-old-0"},
        )
        == "dep-new-2"
    )


def test_id_generico_sin_deployment_id_rechazado_en_parse():
    assert railway_cd.parse_railway_up_output('{"id":"dep-generic-1"}\n') is None
    with pytest.raises(DeployError, match="múltiples"):
        railway_cd.parse_railway_up_output('{"deploymentId":"dep-1"}\n{"deploymentId":"dep-2"}\n')


def test_id_todavia_no_visible_no_se_acepta_prematuramente():
    marker = railway_cd.build_deploy_marker("abc123", "999", "1")
    assert (
        railway_cd.resolve_target_deployment_id(
            "dep-new-1",
            [{"id": "dep-old-0", "status": "SUCCESS", "meta": None}],
            marker,
            before_ids={"dep-old-0"},
        )
        is None
    )


def test_ausencia_de_id_y_marcador_no_selecciona_mas_reciente():
    marker = railway_cd.build_deploy_marker("abc123", "999", "1")
    assert (
        railway_cd.resolve_target_deployment_id(
            None,
            [{"id": "dep-latest-uncorrelated", "status": "SUCCESS", "meta": None}],
            marker,
            before_ids=set(),
        )
        is None
    )


def test_despliegue_fallido_aborta():
    with pytest.raises(DeployError, match="FAILED"):
        railway_cd.poll_deployment_status(
            "dep-new-1",
            lambda: [{"id": "dep-new-1", "status": "FAILED"}],
            max_attempts=2,
            interval_s=0,
            sleep_fn=lambda _: None,
        )


def test_despliegue_historico_rechazado():
    marker = railway_cd.build_deploy_marker("abc123", "999", "1")
    with pytest.raises(DeployError, match="histórico"):
        railway_cd.resolve_target_deployment_id(
            "dep-old-0",
            [{"id": "dep-old-0", "status": "SUCCESS", "meta": {"commitMessage": marker}}],
            marker,
            before_ids={"dep-old-0"},
        )


def test_marcador_contrario_con_id_directo_rechazado():
    marker = railway_cd.build_deploy_marker("abc123", "999", "1")
    with pytest.raises(DeployError, match="marcador contrario"):
        railway_cd.resolve_target_deployment_id(
            "dep-manual-1",
            [{"id": "dep-manual-1", "status": "BUILDING", "meta": {"commitMessage": "manual dashboard deploy"}}],
            marker,
            before_ids=set(),
        )


def test_otro_id_con_marcador_exacto_rechazado():
    marker = railway_cd.build_deploy_marker("abc123", "999", "1")
    with pytest.raises(DeployError, match="ID contradictorio"):
        railway_cd.resolve_target_deployment_id(
            "dep-direct-1",
            [
                {"id": "dep-direct-1", "status": "BUILDING", "meta": None},
                {"id": "dep-other-2", "status": "BUILDING", "meta": {"commitMessage": marker}},
            ],
            marker,
            before_ids=set(),
        )


def test_coincidencia_parcial_entre_intentos_1_y_10_rechazada():
    marker_attempt_1 = railway_cd.build_deploy_marker("abc123", "999", "1")
    marker_attempt_10 = railway_cd.build_deploy_marker("abc123", "999", "10")
    assert (
        railway_cd.resolve_target_deployment_id(
            None,
            [{"id": "dep-10", "status": "BUILDING", "meta": {"commitMessage": marker_attempt_10}}],
            marker_attempt_1,
            before_ids=set(),
        )
        is None
    )
    with pytest.raises(DeployError, match="marcador contrario"):
        railway_cd.resolve_target_deployment_id(
            "dep-10",
            [{"id": "dep-10", "status": "BUILDING", "meta": {"commitMessage": marker_attempt_10}}],
            marker_attempt_1,
            before_ids=set(),
        )


def test_ids_duplicados_y_ambiguos_rechazados():
    marker = railway_cd.build_deploy_marker("abc123", "999", "1")
    with pytest.raises(DeployError, match="ID ambiguo"):
        railway_cd.resolve_target_deployment_id(
            "dep-dup-1",
            [
                {"id": "dep-dup-1", "status": "BUILDING", "meta": None},
                {"id": "dep-dup-1", "status": "BUILDING", "meta": None},
            ],
            marker,
            before_ids=set(),
        )

    with pytest.raises(DeployError, match="ID ambiguo"):
        railway_cd.resolve_target_deployment_id(
            None,
            [
                {"id": "dep-1", "meta": {"commitMessage": marker}},
                {"id": "dep-2", "meta": {"commitMessage": marker}},
            ],
            marker,
            before_ids=set(),
        )

    with pytest.raises(DeployError, match="ID ambiguo"):
        railway_cd.poll_deployment_status(
            "dep-1",
            lambda: [{"id": "dep-1", "status": "SUCCESS"}, {"id": "dep-1", "status": "SUCCESS"}],
            max_attempts=1,
            interval_s=0,
            sleep_fn=lambda _: None,
        )


def test_sha_remoto_obsoleto_rechazado(monkeypatch):
    def fake_run(cmd, **_kwargs):
        assert cmd == ["git", "ls-remote", "origin", "refs/heads/main"]
        return SimpleNamespace(returncode=0, stdout="deadbeef1234567890\trefs/heads/main\n")

    monkeypatch.setattr(railway_cd.subprocess, "run", fake_run)
    remote_sha = railway_cd.get_remote_main_sha("origin")
    assert remote_sha == "deadbeef1234567890"
    with pytest.raises(DeployError, match="SHA obsoleto"):
        railway_cd.check_sha_matches_main("oldsha0000", remote_sha)


def test_healthcheck_de_version_anterior_rechazado_incluso_tras_success():
    with pytest.raises(DeployError, match="sin confirmar previamente"):
        railway_cd.verify_https_health(
            "https://loteria-production-21fd2f4c.up.railway.app/health",
            expected_deployment_id="dep-new-1",
            deployment_confirmed=False,
            fetch_fn=lambda _u: (200, {"X-Deployment-Id": "dep-new-1"}, '{"status":"ok","database":"ok"}'),
        )

    with pytest.raises(DeployError, match="no confirmó el despliegue dep-new-1"):
        railway_cd.verify_https_health(
            "https://loteria-production-21fd2f4c.up.railway.app/health",
            expected_deployment_id="dep-new-1",
            deployment_confirmed=True,
            fetch_fn=lambda _u: (200, {"X-Deployment-Id": "dep-old-0"}, '{"status":"ok","database":"ok"}'),
            max_attempts=2,
            interval_s=0,
            sleep_fn=lambda _: None,
        )


def test_compatibilidad_argumentos_railway_cli():
    assert railway_cd.build_railway_scope_args("loteria", "production", "") == [
        "--service",
        "loteria",
        "--environment",
        "production",
    ]
    assert railway_cd.build_railway_scope_args("loteria", "production", "proj-123") == [
        "--service",
        "loteria",
        "--environment",
        "production",
        "--project",
        "proj-123",
    ]


def test_timeout_en_polling_y_en_healthcheck():
    with pytest.raises(DeployError, match="Timeout"):
        railway_cd.poll_deployment_status(
            "dep-new-1",
            lambda: [{"id": "dep-new-1", "status": "BUILDING"}],
            max_attempts=2,
            interval_s=0,
            sleep_fn=lambda _: None,
        )

    with pytest.raises(DeployError, match="no confirmó el despliegue dep-new-1"):
        railway_cd.verify_https_health(
            "https://loteria-production-21fd2f4c.up.railway.app/health",
            expected_deployment_id="dep-new-1",
            deployment_confirmed=True,
            fetch_fn=lambda _u: (503, {}, '{"status":"degraded"}'),
            max_attempts=2,
            interval_s=0,
            sleep_fn=lambda _: None,
        )


def test_flujo_main_realista_up_con_deployment_id_y_listado_meta_null(monkeypatch):
    sha = "00000000000000000000000000000000deadbeef"
    new_id = "fake-deploy-id-0001"
    old_id = "fake-old-deploy-0000"
    health_url = "https://loteria-production-21fd2f4c.up.railway.app/health"

    monkeypatch.setenv("RAILWAY_TOKEN", "dummy-token-for-unit-test")
    monkeypatch.setenv("TESTED_SHA", sha)
    monkeypatch.setenv("GITHUB_RUN_ID", "99999999999")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.setenv("RAILWAY_SERVICE", "loteria")
    monkeypatch.setenv("RAILWAY_ENVIRONMENT", "production")
    monkeypatch.setenv("RAILWAY_PROJECT_ID", "fake-proj-abc")
    monkeypatch.setenv("HEALTH_URL", health_url)

    def fail_on_network(*_args, **_kwargs):
        raise AssertionError("No debe realizarse ninguna petición de red real durante la prueba.")

    monkeypatch.setattr(railway_cd.urllib.request, "urlopen", fail_on_network)

    list_calls = 0
    health_calls: list[str] = []

    def fake_subprocess_run(cmd, **_kwargs):
        nonlocal list_calls
        if cmd[:2] == ["git", "ls-remote"]:
            return SimpleNamespace(returncode=0, stdout=f"{sha}\trefs/heads/main\n")
        if cmd[:3] == ["railway", "deployment", "list"]:
            list_calls += 1
            if list_calls == 1:
                # before_deployments
                return SimpleNamespace(
                    returncode=0,
                    stdout=json.dumps([{"id": old_id, "status": "SUCCESS", "meta": None}]),
                )
            if list_calls == 2:
                # correlación inicial: meta=None como en Railway CLI 5.75.0 real
                return SimpleNamespace(
                    returncode=0,
                    stdout=json.dumps(
                        [
                            {"id": new_id, "status": "BUILDING", "meta": None},
                            {"id": old_id, "status": "SUCCESS", "meta": None},
                        ]
                    ),
                )
            # polling de estado
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps(
                    [
                        {"id": new_id, "status": "SUCCESS", "meta": None},
                        {"id": old_id, "status": "SUCCESS", "meta": None},
                    ]
                ),
            )
        if cmd[:2] == ["railway", "up"]:
            assert "--detach" in cmd and "--json" in cmd and "--yes" in cmd
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps(
                    {"deploymentId": new_id, "logsUrl": f"https://railway.com/deploy/{new_id}"}
                )
                + "\n",
            )
        raise AssertionError(f"Comando inesperado: {cmd}")

    def fake_fetch_health(url: str):
        health_calls.append(url)
        return (200, {"X-Deployment-Id": new_id}, '{"status":"ok","database":"ok"}')

    monkeypatch.setattr(railway_cd.subprocess, "run", fake_subprocess_run)
    monkeypatch.setattr(railway_cd.time, "sleep", lambda _s: None)
    monkeypatch.setattr(railway_cd, "default_fetch_health", fake_fetch_health)

    assert railway_cd.main() == 0
    assert list_calls == 3
    assert health_calls == [health_url]


def test_cd_requires_explicit_production_enable():
    workflow = (
        _SCRIPT_PATH.parent.parent / "workflows" / "deploy.yml"
    ).read_text(encoding="utf-8")

    condition = workflow.split("    if: >-\n", 1)[1]
    condition = condition.split("\n    concurrency:", 1)[0]

    assert " ".join(condition.split()) == (
        "vars.CD_PRODUCTION_ENABLED == 'true' && "
        "github.event.workflow_run.conclusion == 'success' && "
        "github.event.workflow_run.event == 'push' && "
        "github.event.workflow_run.head_branch == 'main' && "
        "github.event.workflow_run.repository.full_name == github.repository && "
        "github.event.workflow_run.head_repository.full_name == github.repository"
    )
