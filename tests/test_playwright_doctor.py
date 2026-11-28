"""Playwright doctor JSON / human output contract tests."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from devxkit.main import app
from devxkit.playwright.doctor import build_doctor_report, compute_exit_code, format_doctor_json
from devxkit.playwright.env import ToolingStatus
from devxkit.playwright.host_route import ContainerHostRoute
from devxkit.playwright.probe import ProbeResult, Reachability
from tests.cli_assertions import assert_command_options

runner = CliRunner()

_OK_TOOLING = ToolingStatus(
    docker_path="/usr/bin/docker",
    playwright_docker_path="/home/x/.local/bin/playwright-docker",
    is_wsl=True,
)


@pytest.fixture(autouse=True)
def deterministic_wsl_route(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "devxkit.playwright.resolve.resolve_container_host_route",
        lambda **_kwargs: ContainerHostRoute("172.31.189.94", "wsl_outbound_ipv4"),
    )


def _ok_probe(_url: str, **_kwargs: object) -> ProbeResult:
    return ProbeResult(Reachability.OK, "HTTP 200")


def test_cli_doctor_help_lists_json_and_probe_flags() -> None:
    result = runner.invoke(app, ["playwright", "doctor", "--help"])
    assert result.exit_code == 0
    assert_command_options(
        app,
        ["playwright", "doctor"],
        includes=["--url", "--probe-docker", "--strict", "--json"],
    )


def test_doctor_json_healthy_without_url(monkeypatch) -> None:
    monkeypatch.setattr("devxkit.playwright.doctor.inspect_tooling", lambda: _OK_TOOLING)
    result = runner.invoke(app, ["playwright", "doctor", "--json"])
    assert result.exit_code == 0
    data = json.loads(result.stdout)
    assert data["status"] == "OK"
    assert data["exit_code"] == 0
    assert data["strict"] is False
    assert data["target"] is None
    assert data["tooling"]["docker"] == {"status": "OK", "path": "/usr/bin/docker"}
    assert data["tooling"]["playwright_docker"]["status"] == "OK"
    assert data["environment"]["wsl"] is True
    assert data["environment"]["extra_args"] == []
    assert data["docker_probe"]["requested"] is False
    assert data["docker_probe"]["executed"] is False
    assert data["docker_probe"]["status"] == "SKIPPED"
    assert data["docker_probe"]["reason"] == "not_requested"
    assert "OK" not in result.stdout.split("{", 1)[0]
    assert result.stdout.lstrip().startswith("{")


def test_doctor_json_missing_docker(monkeypatch) -> None:
    monkeypatch.setattr(
        "devxkit.playwright.doctor.inspect_tooling",
        lambda: ToolingStatus(None, "/bin/playwright-docker", True),
    )
    result = runner.invoke(app, ["playwright", "doctor", "--json"])
    assert result.exit_code == 1
    data = json.loads(result.stdout)
    assert data["status"] == "FAIL"
    assert data["exit_code"] == 1
    assert data["tooling"]["docker"] == {"status": "FAIL", "path": None}
    assert result.stdout.lstrip().startswith("{")
    assert "FAIL  docker" not in result.stdout


def test_doctor_json_missing_playwright_docker(monkeypatch) -> None:
    monkeypatch.setattr(
        "devxkit.playwright.doctor.inspect_tooling",
        lambda: ToolingStatus("/usr/bin/docker", None, True),
    )
    result = runner.invoke(app, ["playwright", "doctor", "--json"])
    assert result.exit_code == 1
    data = json.loads(result.stdout)
    assert data["status"] == "FAIL"
    assert data["tooling"]["playwright_docker"] == {"status": "FAIL", "path": None}


def test_doctor_json_loopback_target(monkeypatch) -> None:
    monkeypatch.setattr("devxkit.playwright.doctor.inspect_tooling", lambda: _OK_TOOLING)
    monkeypatch.setattr("devxkit.playwright.resolve.probe_http", _ok_probe)
    result = runner.invoke(
        app,
        ["playwright", "doctor", "--url", "http://127.0.0.1:8000", "--json"],
    )
    assert result.exit_code == 0
    data = json.loads(result.stdout)
    assert data["target"] is not None
    assert data["target"]["bridge_required"] is True
    assert data["target"]["docker_url_preview"] is None
    assert data["target"]["host_reachability"] == "OK"


def test_doctor_json_loopback_probe_docker_warn(monkeypatch) -> None:
    monkeypatch.setattr("devxkit.playwright.doctor.inspect_tooling", lambda: _OK_TOOLING)
    monkeypatch.setattr("devxkit.playwright.resolve.probe_http", _ok_probe)
    result = runner.invoke(
        app,
        [
            "playwright",
            "doctor",
            "--url",
            "http://127.0.0.1:8000",
            "--probe-docker",
            "--json",
        ],
    )
    assert result.exit_code == 0
    data = json.loads(result.stdout)
    assert data["status"] == "WARN"
    assert data["exit_code"] == 0
    assert data["docker_probe"]["requested"] is True
    assert data["docker_probe"]["executed"] is False
    assert data["docker_probe"]["status"] == "SKIPPED"
    assert data["docker_probe"]["reason"] == "loopback_bridge_owned_by_run"


def test_doctor_json_loopback_probe_docker_strict(monkeypatch) -> None:
    monkeypatch.setattr("devxkit.playwright.doctor.inspect_tooling", lambda: _OK_TOOLING)
    monkeypatch.setattr("devxkit.playwright.resolve.probe_http", _ok_probe)
    result = runner.invoke(
        app,
        [
            "playwright",
            "doctor",
            "--url",
            "http://127.0.0.1:8000",
            "--probe-docker",
            "--strict",
            "--json",
        ],
    )
    assert result.exit_code == 1
    data = json.loads(result.stdout)
    assert data["status"] == "WARN"
    assert data["strict"] is True
    assert data["exit_code"] == 1


def test_doctor_json_non_loopback_probe_ok(monkeypatch) -> None:
    monkeypatch.setattr("devxkit.playwright.doctor.inspect_tooling", lambda: _OK_TOOLING)
    monkeypatch.setattr("devxkit.playwright.resolve.probe_http", _ok_probe)

    def _docker_ok(**_kwargs: object) -> ProbeResult:
        return ProbeResult(Reachability.OK, "container fetch ok")

    monkeypatch.setattr("devxkit.playwright.doctor.probe_docker_http", _docker_ok)
    result = runner.invoke(
        app,
        [
            "playwright",
            "doctor",
            "--url",
            "http://10.0.0.5:9000",
            "--probe-docker",
            "--json",
        ],
    )
    assert result.exit_code == 0
    data = json.loads(result.stdout)
    assert data["status"] == "OK"
    assert data["docker_probe"]["requested"] is True
    assert data["docker_probe"]["executed"] is True
    assert data["docker_probe"]["status"] == "OK"
    assert data["docker_probe"]["detail"] == "container fetch ok"


def test_doctor_json_non_loopback_probe_fail(monkeypatch) -> None:
    monkeypatch.setattr("devxkit.playwright.doctor.inspect_tooling", lambda: _OK_TOOLING)
    monkeypatch.setattr("devxkit.playwright.resolve.probe_http", _ok_probe)

    def _docker_fail(**_kwargs: object) -> ProbeResult:
        return ProbeResult(Reachability.FAIL, "connection refused")

    monkeypatch.setattr("devxkit.playwright.doctor.probe_docker_http", _docker_fail)
    result = runner.invoke(
        app,
        [
            "playwright",
            "doctor",
            "--url",
            "http://10.0.0.5:9000",
            "--probe-docker",
            "--json",
        ],
    )
    assert result.exit_code == 1
    data = json.loads(result.stdout)
    assert data["status"] == "FAIL"
    assert data["docker_probe"]["status"] == "FAIL"
    assert data["docker_probe"]["executed"] is True
    assert "connection refused" in (data["docker_probe"]["detail"] or "")


def test_doctor_human_mode_still_prints_ok_lines(monkeypatch) -> None:
    monkeypatch.setattr("devxkit.playwright.doctor.inspect_tooling", lambda: _OK_TOOLING)
    result = runner.invoke(app, ["playwright", "doctor"])
    assert result.exit_code == 0
    assert "OK    docker:" in result.stdout
    assert "OK    playwright-docker:" in result.stdout
    assert not result.stdout.lstrip().startswith("{")


def test_compute_exit_code_policy() -> None:
    assert compute_exit_code("OK", strict=False) == 0
    assert compute_exit_code("WARN", strict=False) == 0
    assert compute_exit_code("WARN", strict=True) == 1
    assert compute_exit_code("FAIL", strict=False) == 1
    assert compute_exit_code("FAIL", strict=True) == 1


def test_build_doctor_report_unit_without_cli() -> None:
    report = build_doctor_report(tooling=_OK_TOOLING, strict=False)
    assert report.status == "OK"
    payload = json.loads(format_doctor_json(report))
    assert payload["docker_probe"]["reason"] == "not_requested"
