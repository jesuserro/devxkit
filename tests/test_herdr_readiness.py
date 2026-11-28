"""Unit tests for read-only Herdr readiness probes (no live Herdr required)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from devxkit.agent.herdr_readiness import (
    COCKPIT_PLUGIN_ID,
    HerdrReadinessDeps,
    collect_herdr_readiness_checks,
    parse_integration_status,
)


def _completed(stdout: str = "", *, returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr="")


def test_parse_integration_status_current_and_missing() -> None:
    stdout = """
codex: current (v8) (/home/example/.codex/herdr-agent-state.sh)
cursor: current (v1) (/home/example/.cursor/herdr-agent-state.sh)
claude: not installed (/home/example/.claude/hooks/herdr-agent-state.sh)
"""
    parsed = parse_integration_status(stdout)
    assert parsed["codex"] == "current"
    assert parsed["cursor"] == "current"
    assert parsed["claude"] == "not_installed"


def _plugin_payload(source: Path, *, enabled: bool = True) -> str:
    return json.dumps(
        {
            "result": {
                "type": "plugin_list",
                "plugins": [
                    {
                        "plugin_id": COCKPIT_PLUGIN_ID,
                        "plugin_root": str(source),
                        "enabled": enabled,
                    }
                ],
            }
        }
    )


def test_collect_warns_when_herdr_missing(tmp_path: Path) -> None:
    deps = HerdrReadinessDeps(
        which=lambda _name: None,
        run=lambda *_a, **_k: _completed(),
        home=tmp_path,
    )
    checks = {check.name: check for check in collect_herdr_readiness_checks(tmp_path, deps=deps)}

    assert checks["Herdr"].status == "WARN"
    assert checks["Herdr integrations"].status == "WARN"
    assert checks["cursor-agent"].status == "WARN"
    assert checks["Herdr cockpit plugin"].status == "WARN"
    assert checks["Codex DIL policy"].status == "OK"
    assert not any(check.status == "ERROR" for check in checks.values())


def test_collect_ok_from_consumer_without_local_manifest(monkeypatch, tmp_path: Path) -> None:
    plugin_dir = (
        tmp_path / "installed-devxkit" / "devxkit" / "assets" / "herdr" / "jesuserro-cockpit"
    )
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "herdr-plugin.toml").write_text("id = 'jesuserro.cockpit'\n", encoding="utf-8")
    consumer = tmp_path / "consumer"
    consumer.mkdir()
    monkeypatch.setattr(
        "devxkit.herdr.distribution.herdr_cockpit_root",
        lambda: plugin_dir,
    )
    home = tmp_path / "home"
    (home / ".codex").mkdir(parents=True)
    (home / ".codex" / "dil.config.toml").write_text(
        'approval_policy = "never"\nsandbox_mode = "workspace-write"\n',
        encoding="utf-8",
    )

    def which(name: str) -> str | None:
        if name == "herdr":
            return "/usr/bin/herdr"
        if name == "cursor-agent":
            return "/usr/bin/cursor-agent"
        return None

    def run(argv, **_kwargs):
        if argv[1:] == ["--version"]:
            return _completed("herdr 0.9.1\n")
        if argv[1:] == ["integration", "status"]:
            return _completed(
                "codex: current (v8) (/tmp/codex)\ncursor: current (v1) (/tmp/cursor)\n"
            )
        if argv[1:3] == ["plugin", "list"]:
            return _completed(_plugin_payload(plugin_dir))
        return _completed(returncode=1)

    deps = HerdrReadinessDeps(which=which, run=run, home=home)
    checks = {check.name: check for check in collect_herdr_readiness_checks(consumer, deps=deps)}

    assert checks["Herdr"].status == "OK"
    assert checks["Herdr"].message == "herdr 0.9.1"
    assert checks["Herdr integrations"].status == "OK"
    assert "codex: current" in checks["Herdr integrations"].message
    assert "cursor: current" in checks["Herdr integrations"].message
    assert checks["cursor-agent"].status == "OK"
    assert checks["Herdr cockpit plugin"].status == "OK"
    assert str(plugin_dir.resolve()) in checks["Herdr cockpit plugin"].message
    assert not (consumer / "integrations" / "herdr" / "jesuserro-cockpit").exists()
    assert checks["Codex DIL policy"].status == "OK"
    assert "approval_policy=never" in checks["Codex DIL policy"].message
    assert "sandbox_mode=workspace-write" in checks["Codex DIL policy"].message
    assert "HOME overlay matches" in checks["Codex DIL policy"].message


def test_collect_uses_checkout_cockpit_source() -> None:
    from devxkit.herdr.distribution import canonical_cockpit_source

    source = canonical_cockpit_source()

    assert source.parts[-3:] == ("integrations", "herdr", "jesuserro-cockpit")
    assert (source / "herdr-plugin.toml").is_file()


def test_cockpit_probe_preserves_distribution_states_and_never_mutates(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "installed" / "jesuserro-cockpit"
    source.mkdir(parents=True)
    (source / "herdr-plugin.toml").write_text('id = "jesuserro.cockpit"\n', encoding="utf-8")
    wrong_source = tmp_path / "other-cockpit"
    wrong_source.mkdir()
    stale_source = tmp_path / "removed-cockpit"
    monkeypatch.setattr(
        "devxkit.herdr.distribution.herdr_cockpit_root",
        lambda: source,
    )

    scenarios = {
        "current": _plugin_payload(source),
        "disabled": _plugin_payload(source, enabled=False),
        "wrong_source": _plugin_payload(wrong_source),
        "stale": _plugin_payload(stale_source),
        "missing": json.dumps({"result": {"type": "plugin_list", "plugins": []}}),
    }

    for expected_state, payload in scenarios.items():
        calls: list[list[str]] = []

        def run(argv, _calls=calls, _payload=payload, **_kwargs):
            _calls.append(list(argv))
            if argv[1:] == ["--version"]:
                return _completed("herdr 0.9.1\n")
            if argv[1:] == ["integration", "status"]:
                return _completed("codex: current (/tmp/codex)\ncursor: current (/tmp/cursor)\n")
            if argv[1:3] == ["plugin", "list"]:
                return _completed(_payload)
            return _completed(returncode=1)

        deps = HerdrReadinessDeps(which=lambda _name: "/usr/bin/tool", run=run)
        checks = {
            check.name: check for check in collect_herdr_readiness_checks(tmp_path, deps=deps)
        }
        cockpit = checks["Herdr cockpit plugin"]

        assert cockpit.status == ("OK" if expected_state == "current" else "WARN")
        assert expected_state in cockpit.message
        assert all(call[1:3] != ["plugin", "link"] for call in calls)


def test_cockpit_probe_warns_for_missing_source_and_malformed_herdr_response(
    monkeypatch, tmp_path: Path
) -> None:
    from devxkit.herdr.distribution import HerdrDistributionError

    def missing_cockpit_source() -> Path:
        raise HerdrDistributionError(
            "DevXKit cockpit source is missing from the installed package and checkout"
        )

    monkeypatch.setattr(
        "devxkit.herdr.distribution.canonical_cockpit_source",
        missing_cockpit_source,
    )
    deps = HerdrReadinessDeps(
        which=lambda _name: "/usr/bin/tool", run=lambda *_a, **_k: _completed()
    )

    checks = {check.name: check for check in collect_herdr_readiness_checks(tmp_path, deps=deps)}

    assert checks["Herdr cockpit plugin"].status == "WARN"
    assert "source is missing" in checks["Herdr cockpit plugin"].message

    source = tmp_path / "installed" / "jesuserro-cockpit"
    source.mkdir(parents=True)
    (source / "herdr-plugin.toml").write_text('id = "jesuserro.cockpit"\n', encoding="utf-8")
    monkeypatch.setattr("devxkit.herdr.distribution.canonical_cockpit_source", lambda: source)

    def malformed_run(argv, **_kwargs):
        if argv[1:3] == ["plugin", "list"]:
            return _completed("not-json")
        return _completed()

    malformed = HerdrReadinessDeps(which=lambda _name: "/usr/bin/tool", run=malformed_run)
    checks = {
        check.name: check for check in collect_herdr_readiness_checks(tmp_path, deps=malformed)
    }

    assert checks["Herdr cockpit plugin"].status == "WARN"
    assert "invalid JSON response" in checks["Herdr cockpit plugin"].message


def test_collect_warns_when_required_integration_not_current(tmp_path: Path) -> None:
    def which(name: str) -> str | None:
        return "/usr/bin/herdr" if name == "herdr" else None

    def run(argv, **_kwargs):
        if argv[1:] == ["--version"]:
            return _completed("herdr 0.9.1\n")
        if argv[1:] == ["integration", "status"]:
            return _completed(
                "codex: current (v8) (/tmp/codex)\ncursor: not installed (/tmp/cursor)\n"
            )
        return _completed(returncode=1)

    deps = HerdrReadinessDeps(which=which, run=run)
    checks = {check.name: check for check in collect_herdr_readiness_checks(tmp_path, deps=deps)}
    assert checks["Herdr integrations"].status == "WARN"
    assert "cursor: not_installed" in checks["Herdr integrations"].message
