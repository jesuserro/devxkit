"""Tests for delivery status read-only readiness report."""

import json
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.delivery.status import build_delivery_status_report
from devxkit.main import app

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


def test_delivery_status_local_ready_on_main_with_notes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _setup_repo(tmp_path)
    (root / "releases").mkdir()
    (root / "releases" / "v0.9.19.md").write_text("# notes\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "--quiet", "-m", "notes")
    monkeypatch.chdir(root)

    result = runner.invoke(app, ["delivery", "status", "--json"])

    assert result.exit_code == 0
    data = json.loads(result.stdout)
    assert data["readiness"] == "ready"
    assert data["release"]["notes_present"] is True
    assert data["ci"] is None


def test_delivery_status_no_validation_commands(tmp_path: Path, monkeypatch) -> None:
    root = _setup_repo(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "test"\n', encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "--quiet", "-m", "config")
    monkeypatch.chdir(root)

    report = build_delivery_status_report(root)

    assert report.readiness == "not_ready"
    assert "no validation commands configured" in report.blockers
