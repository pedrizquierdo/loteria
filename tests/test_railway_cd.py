"""Pruebas focalizadas con mocks para el guardián de despliegue CD en Railway."""

import importlib.util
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
    direct_id = railway_cd.parse_railway_up_output('{"type":"build"}\n{"deploymentId":"dep-new-1"}\n')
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


def test_id_todavia_no_visible_no_se_acepta_prematuramente():
    marker = railway_cd.build_deploy_marker("abc123", "999", "1")
    assert (
        railway_cd.resolve_target_deployment_id(
            "dep-new-1",
            [{"id": "dep-old-0", "status": "SUCCESS", "meta": {"commitMessage": "gh-cd:old:run-1-attempt-1"}}],
            marker,
            before_ids={"dep-old-0"},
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


def test_despliegue_ajeno_sin_marcador_rechazado():
    marker = railway_cd.build_deploy_marker("abc123", "999", "1")
    with pytest.raises(DeployError, match="ajeno o sin marcador exacto"):
        railway_cd.resolve_target_deployment_id(
            "dep-manual-1",
            [{"id": "dep-manual-1", "status": "BUILDING", "meta": {"commitMessage": "manual dashboard deploy"}}],
            marker,
            before_ids=set(),
        )


def test_coincidencia_parcial_entre_intentos_1_y_10_rechazada():
    marker_attempt_1 = railway_cd.build_deploy_marker("abc123", "999", "1")
    marker_attempt_10 = railway_cd.build_deploy_marker("abc123", "999", "10")
    # Attempt 1 NO debe correlacionar con attempt 10 (ni por subcadena)
    assert (
        railway_cd.resolve_target_deployment_id(
            None,
            [{"id": "dep-10", "status": "BUILDING", "meta": {"commitMessage": marker_attempt_10}}],
            marker_attempt_1,
            before_ids=set(),
        )
        is None
    )
    with pytest.raises(DeployError, match="ajeno o sin marcador exacto"):
        railway_cd.resolve_target_deployment_id(
            "dep-10",
            [{"id": "dep-10", "status": "BUILDING", "meta": {"commitMessage": marker_attempt_10}}],
            marker_attempt_1,
            before_ids=set(),
        )


def test_id_ambiguo_rechazado():
    with pytest.raises(DeployError, match="múltiples"):
        railway_cd.parse_railway_up_output('{"id":"dep-1"}\n{"id":"dep-2"}\n')

    marker = railway_cd.build_deploy_marker("abc123", "999", "1")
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

    # Incluso cuando el nuevo despliegue reportó SUCCESS, un 200 saludable con ID anterior se rechaza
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


def test_cd_requires_explicit_production_enable():
    workflow = (
        _SCRIPT_PATH.parent.parent / "workflows" / "deploy.yml"
    ).read_text(encoding="utf-8")

    # Verify the complete job-level deployment condition.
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
