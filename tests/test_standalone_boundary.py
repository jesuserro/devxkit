"""Standalone DevXKit must not require a dotfiles checkout."""

from __future__ import annotations

from importlib.metadata import version
from pathlib import Path

from typer.testing import CliRunner

from devxkit.agent.capabilities import build_capabilities
from devxkit.assets import gitnexus_scripts_root, mcp_manifest_path, skills_root
from devxkit.gitnexus.cli import _resolve_gitnexus_script
from devxkit.main import app
from devxkit.skills.discovery import build_skills_index


def _without_dotfiles(monkeypatch, home: Path) -> None:
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("DEVXKIT_DOTFILES_ROOT", raising=False)
    monkeypatch.delenv("DOTFILES_ROOT", raising=False)


def test_version_runs_without_dotfiles(monkeypatch, tmp_path: Path) -> None:
    _without_dotfiles(monkeypatch, tmp_path)

    result = CliRunner().invoke(app, ["--version"])

    assert result.exit_code == 0
    assert result.stdout == f"devxkit {version('devxkit')}\n"


def test_capabilities_use_packaged_manifest_without_dotfiles(monkeypatch, tmp_path: Path) -> None:
    _without_dotfiles(monkeypatch, tmp_path)

    catalog = build_capabilities(tmp_path)

    assert mcp_manifest_path().is_file()
    assert {item["id"] for item in catalog["mcps"]} >= {"github", "gitnexus", "serena"}


def test_core_skills_use_packaged_assets_without_dotfiles(monkeypatch, tmp_path: Path) -> None:
    _without_dotfiles(monkeypatch, tmp_path)
    (tmp_path / ".git").mkdir()

    index = build_skills_index(tmp_path)

    assert skills_root().is_dir()
    effective_ids = {record.id for record in index.records if record.effective}
    assert {"devxkit-agent-flow", "devxkit-safe-stash", "devxkit-release"} <= effective_ids
    assert index.paths.dotfiles_root is None


def test_gitnexus_helpers_resolve_from_package_without_dotfiles(
    monkeypatch,
    tmp_path: Path,
) -> None:
    _without_dotfiles(monkeypatch, tmp_path)

    root, script = _resolve_gitnexus_script("gnx-analyze-here.sh")

    assert root == gitnexus_scripts_root()
    assert script.is_file()
    assert "dotfiles" not in str(script)
