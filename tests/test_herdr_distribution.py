"""DevXKit-owned Herdr cockpit distribution contracts."""

from __future__ import annotations

import json
import os
import subprocess
import tomllib
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.herdr.distribution import (
    COCKPIT_PLUGIN_ID,
    HerdrDeps,
    canonical_cockpit_source,
    inspect_cockpit,
    reconcile_cockpit,
)
from devxkit.main import app

runner = CliRunner()


def _completed(stdout: str = "", *, returncode: int = 0, stderr: str = ""):
    return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr=stderr)


def _plugin_payload(source: Path, *, enabled: bool = True, warnings: list[str] | None = None):
    return json.dumps(
        {
            "id": "cli:plugin",
            "result": {
                "type": "plugin_list",
                "plugins": [
                    {
                        "plugin_id": COCKPIT_PLUGIN_ID,
                        "name": "Jesús Erro Cockpit",
                        "version": "0.3.0",
                        "manifest_path": str(source / "herdr-plugin.toml"),
                        "plugin_root": str(source),
                        "enabled": enabled,
                        "warnings": warnings or [],
                    }
                ],
            },
        }
    )


def _source(tmp_path: Path) -> Path:
    source = tmp_path / "devxkit" / "cockpit"
    source.mkdir(parents=True)
    (source / "herdr-plugin.toml").write_text('id = "jesuserro.cockpit"\n', encoding="utf-8")
    return source.resolve()


def test_canonical_source_is_devxkit_owned_and_ignores_dotfiles(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("DEVXKIT_DOTFILES_ROOT", str(tmp_path / "dotfiles"))

    source = canonical_cockpit_source()

    assert (source / "herdr-plugin.toml").is_file()
    assert "dotfiles" not in source.parts
    assert source.name == "jesuserro-cockpit"


def test_wheel_configuration_bundles_canonical_cockpit_source() -> None:
    repository = Path(__file__).resolve().parents[1]
    with (repository / "pyproject.toml").open("rb") as handle:
        project = tomllib.load(handle)

    force_include = project["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    assert force_include["integrations/herdr/jesuserro-cockpit"] == (
        "devxkit/assets/herdr/jesuserro-cockpit"
    )


@pytest.mark.parametrize(
    ("registered_source", "enabled", "exists", "expected_state"),
    [
        ("same", True, True, "current"),
        ("same", False, True, "disabled"),
        ("other", True, True, "wrong_source"),
        ("other", True, False, "stale"),
    ],
)
def test_status_diagnoses_link_state(
    tmp_path: Path,
    registered_source: str,
    enabled: bool,
    exists: bool,
    expected_state: str,
) -> None:
    source = _source(tmp_path)
    linked = source if registered_source == "same" else tmp_path / "old-cockpit"
    if registered_source == "other" and exists:
        linked.mkdir()

    deps = HerdrDeps(
        which=lambda _name: "/usr/bin/herdr",
        run=lambda *_args, **_kwargs: _completed(_plugin_payload(linked, enabled=enabled)),
    )

    status = inspect_cockpit(source=source, deps=deps)

    assert status.state == expected_state
    assert status.source == source
    assert status.registered_source == linked.resolve()


def test_status_reports_missing_plugin(tmp_path: Path) -> None:
    source = _source(tmp_path)
    deps = HerdrDeps(
        which=lambda _name: "/usr/bin/herdr",
        run=lambda *_args, **_kwargs: _completed(
            json.dumps({"result": {"type": "plugin_list", "plugins": []}})
        ),
    )

    status = inspect_cockpit(source=source, deps=deps)

    assert status.state == "missing"
    assert status.registered_source is None


def test_repeated_reconcile_is_idempotent(tmp_path: Path) -> None:
    source = _source(tmp_path)
    calls: list[list[str]] = []

    def run(argv, **_kwargs):
        calls.append(list(argv))
        return _completed(_plugin_payload(source))

    deps = HerdrDeps(which=lambda _name: "/usr/bin/herdr", run=run)

    first = reconcile_cockpit(source=source, deps=deps)
    second = reconcile_cockpit(source=source, deps=deps)

    assert first.action == "unchanged"
    assert second.action == "unchanged"
    assert second.bridge_readiness == "not_applicable"
    assert calls == [
        ["/usr/bin/herdr", "plugin", "list", "--plugin", COCKPIT_PLUGIN_ID, "--json"],
        ["/usr/bin/herdr", "plugin", "list", "--plugin", COCKPIT_PLUGIN_ID, "--json"],
    ]


def test_reconcile_dry_run_reports_without_linking(tmp_path: Path) -> None:
    source = _source(tmp_path)
    calls: list[list[str]] = []

    def run(argv, **_kwargs):
        calls.append(list(argv))
        return _completed(json.dumps({"result": {"type": "plugin_list", "plugins": []}}))

    result = reconcile_cockpit(
        source=source,
        deps=HerdrDeps(which=lambda _name: "/usr/bin/herdr", run=run),
        dry_run=True,
    )

    assert result.action == "would_link"
    assert result.dry_run is True
    assert len(calls) == 1


@pytest.mark.parametrize("initial_state", ["missing", "disabled", "wrong_source", "stale"])
def test_reconcile_links_expected_source_and_verifies_result(
    tmp_path: Path, initial_state: str
) -> None:
    source = _source(tmp_path)
    old_source = tmp_path / "old-cockpit"
    if initial_state == "wrong_source":
        old_source.mkdir()
    linked = False
    calls: list[list[str]] = []

    def run(argv, **_kwargs):
        nonlocal linked
        calls.append(list(argv))
        if argv[1:3] == ["plugin", "link"]:
            linked = True
            return _completed()
        if linked:
            return _completed(_plugin_payload(source))
        if initial_state == "missing":
            return _completed(json.dumps({"result": {"type": "plugin_list", "plugins": []}}))
        if initial_state == "disabled":
            return _completed(_plugin_payload(source, enabled=False))
        return _completed(_plugin_payload(old_source))

    result = reconcile_cockpit(
        source=source,
        deps=HerdrDeps(which=lambda _name: "/usr/bin/herdr", run=run),
    )

    expected_action = "linked" if initial_state == "missing" else "relinked"
    assert result.action == expected_action
    assert result.status.state == "current"
    assert result.bridge_readiness == "not_applicable"
    assert "autostart is disabled" in result.readiness_message
    assert calls[1] == ["/usr/bin/herdr", "plugin", "link", str(source), "--enabled"]


def test_cli_status_json_reports_resolved_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _source(tmp_path)
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    herdr = fake_bin / "herdr"
    payload = _plugin_payload(source)
    herdr.write_text(
        f"#!/usr/bin/env python3\nprint({payload!r})\n",
        encoding="utf-8",
    )
    herdr.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setattr("devxkit.herdr.cli.canonical_cockpit_source", lambda: source)

    result = runner.invoke(app, ["herdr", "cockpit", "status", "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["state"] == "current"
    assert payload["source"] == str(source)
    assert payload["registered_source"] == str(source)


def test_status_payload_points_stale_registration_at_link(tmp_path: Path) -> None:
    from devxkit.herdr.distribution import status_payload

    source = _source(tmp_path)
    gone = tmp_path / "removed-legacy-tool" / "cockpit"
    deps = HerdrDeps(
        which=lambda _n: "/bin/herdr",
        run=lambda _argv, **_k: _completed(_plugin_payload(gone)),
    )
    stale = status_payload(inspect_cockpit(source=source, deps=deps))
    assert stale["state"] == "stale" and stale["next_action"] == "devxkit herdr cockpit link"
    deps = HerdrDeps(
        which=lambda _n: "/bin/herdr",
        run=lambda _argv, **_k: _completed(_plugin_payload(source)),
    )
    assert status_payload(inspect_cockpit(source=source, deps=deps))["next_action"] is None
