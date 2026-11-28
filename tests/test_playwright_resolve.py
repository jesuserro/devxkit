"""Resolve/doctor planning tests — no ephemeral ports materialized."""

import json

from typer.testing import CliRunner

from devxkit.main import app
from devxkit.playwright.env import ToolingStatus
from devxkit.playwright.host_route import ContainerHostRoute
from devxkit.playwright.probe import ProbeResult, Reachability
from devxkit.playwright.resolve import resolve_target
from tests.cli_assertions import assert_command_options

runner = CliRunner()


def _ok_probe(_url: str, **_kwargs: object) -> ProbeResult:
    return ProbeResult(Reachability.OK, "HTTP 200")


def test_resolve_loopback_does_not_emit_ephemeral_port(monkeypatch) -> None:
    monkeypatch.setattr("devxkit.playwright.resolve.probe_http", _ok_probe)
    tooling = ToolingStatus(
        docker_path="/usr/bin/docker",
        playwright_docker_path="/home/x/.local/bin/playwright-docker",
        is_wsl=True,
    )
    report = resolve_target(
        "http://127.0.0.1:8000",
        tooling=tooling,
        probe_host=True,
        host_route=ContainerHostRoute("172.31.189.94", "wsl_outbound_ipv4"),
    )
    assert report.bridge_required is True
    assert report.docker_url_preview is None
    assert "dynamically" in report.docker_url_strategy
    assert "<ephemeral-port>" in report.docker_url_strategy
    assert report.to_dict()["docker_url_preview"] is None


def test_resolve_non_loopback_preview_uses_same_port() -> None:
    tooling = ToolingStatus("/usr/bin/docker", "/bin/playwright-docker", False)
    report = resolve_target(
        "http://10.0.0.5:9000",
        tooling=tooling,
        probe_host=False,
    )
    assert report.bridge_required is False
    assert report.docker_url_preview == "http://hostmachine:9000/"


def test_cli_resolve_help() -> None:
    result = runner.invoke(app, ["playwright", "resolve", "--help"])
    assert result.exit_code == 0
    assert_command_options(app, ["playwright", "resolve"], includes=["--url"])


def test_cli_playwright_help_lists_commands() -> None:
    result = runner.invoke(app, ["playwright", "--help"])
    assert result.exit_code == 0
    assert "doctor" in result.stdout
    assert "resolve" in result.stdout
    assert "run" in result.stdout


def test_cli_resolve_json_shape(monkeypatch) -> None:
    monkeypatch.setattr(
        "devxkit.playwright.resolve.inspect_tooling",
        lambda: ToolingStatus("/usr/bin/docker", "/bin/playwright-docker", True),
    )
    monkeypatch.setattr("devxkit.playwright.resolve.probe_http", _ok_probe)
    monkeypatch.setattr(
        "devxkit.playwright.resolve.resolve_container_host_route",
        lambda **_kwargs: ContainerHostRoute("172.31.189.94", "wsl_outbound_ipv4"),
    )
    result = runner.invoke(
        app,
        ["playwright", "resolve", "--url", "http://127.0.0.1:8000", "--json"],
    )
    assert result.exit_code == 0
    data = json.loads(result.stdout)
    assert data["bridge_required"] is True
    assert data["docker_url_preview"] is None
