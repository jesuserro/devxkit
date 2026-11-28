"""Tests for delivery status read-only readiness report."""

import json
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.delivery.status import build_delivery_status_report
from devxkit.main import app
from devxkit.release.core import ReleaseError

runner = CliRunner()


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True)


def _setup_repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "--quiet", "-b", "main")
    _git(tmp_path, "config", "user.email", "test@example.invalid")
    _git(tmp_path, "config", "user.name", "Test")
    (tmp_path / ".project.toml").write_text(
        '[project]\nname = "test"\n\n[devxkit.agent.validation]\ncommands = ["true"]\n',
        encoding="utf-8",
    )
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "test"\nversion = "0.9.19"\n',
        encoding="utf-8",
    )
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "--quiet", "-m", "init")
    return tmp_path


def test_delivery_status_local_not_ready_on_feature_branch(tmp_path: Path, monkeypatch) -> None:
    root = _setup_repo(tmp_path)
    _git(root, "checkout", "--quiet", "-b", "feature")
    monkeypatch.chdir(root)

    result = runner.invoke(app, ["delivery", "status", "--json"])

    assert result.exit_code == 1
    data = json.loads(result.stdout)
    assert data["schema_version"] == 1
    assert data["readiness"] == "not_ready"
    assert any("current branch must be main" in b for b in data["blockers"])
    assert data["ci"] is None
    assert data["validation"]["executed"] is False


def test_delivery_status_local_unknown_without_ci_or_origin_main(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Static validation + notes on main is unverified, not ready."""
    root = _setup_repo(tmp_path)
    (root / "releases").mkdir()
    (root / "releases" / "v0.9.19.md").write_text("# notes\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "--quiet", "-m", "notes")
    monkeypatch.chdir(root)

    result = runner.invoke(app, ["delivery", "status", "--json"])

    assert result.exit_code == 0
    data = json.loads(result.stdout)
    assert data["readiness"] == "unknown"
    assert data["release"]["notes_present"] is True
    assert data["release"]["main_synchronized"] is None
    assert data["ci"] is None
    assert data["validation"]["executed"] is False
    assert any("origin/main" in item for item in data["unverified"])
    assert any("CI/GitHub" in item for item in data["unverified"])
    assert any("static-only" in w for w in data["warnings"])


def test_delivery_status_local_unknown_when_origin_main_synced_without_ci(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _setup_repo(tmp_path)
    (root / "releases").mkdir()
    (root / "releases" / "v0.9.19.md").write_text("# notes\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "--quiet", "-m", "notes")
    _git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    monkeypatch.chdir(root)

    result = runner.invoke(app, ["delivery", "status", "--json"])

    assert result.exit_code == 0
    data = json.loads(result.stdout)
    assert data["readiness"] == "unknown"
    assert data["release"]["main_synchronized"] is True
    assert any("CI/GitHub" in item for item in data["unverified"])


def test_delivery_status_no_validation_commands(tmp_path: Path, monkeypatch) -> None:
    root = _setup_repo(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "test"\n', encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "--quiet", "-m", "config")
    monkeypatch.chdir(root)

    report = build_delivery_status_report(root)

    assert report.readiness == "not_ready"
    assert "no validation commands configured" in report.blockers


def test_delivery_status_ci_error_is_unknown_not_proven_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _setup_repo(tmp_path)
    (root / "releases").mkdir()
    (root / "releases" / "v0.9.19.md").write_text("# notes\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "--quiet", "-m", "notes")
    _git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    monkeypatch.chdir(root)

    def _boom(_root: Path, _version: str):
        raise ReleaseError("simulated release plan failure")

    monkeypatch.setattr("devxkit.delivery.status.build_release_plan", _boom)

    result = runner.invoke(app, ["delivery", "status", "--ci", "--json"])

    assert result.exit_code == 0
    data = json.loads(result.stdout)
    assert data["readiness"] == "unknown"
    assert data["ci"]["status"] == "error"
    assert "simulated release plan failure" in data["ci"]["error"]
    assert not any("simulated release plan failure" in b for b in data["blockers"])
    assert any("CI query error" in item for item in data["unverified"])


def test_delivery_status_ci_blockers_remain_not_ready(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _setup_repo(tmp_path)
    (root / "releases").mkdir()
    (root / "releases" / "v0.9.19.md").write_text("# notes\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "--quiet", "-m", "notes")
    _git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    monkeypatch.chdir(root)

    class _Plan:
        version = type("V", (), {"value": "0.9.19", "tag": "v0.9.19"})()
        state = type("S", (), {"value": "fresh"})()
        can_create = False
        blockers = ("origin remote is missing",)
        warnings = ()

    monkeypatch.setattr(
        "devxkit.delivery.status.build_release_plan",
        lambda *_a, **_k: _Plan(),
    )

    result = runner.invoke(app, ["delivery", "status", "--ci", "--json"])

    assert result.exit_code == 1
    data = json.loads(result.stdout)
    assert data["readiness"] == "not_ready"
    assert data["ci"]["status"] == "blocked"
    assert "origin remote is missing" in data["blockers"]
