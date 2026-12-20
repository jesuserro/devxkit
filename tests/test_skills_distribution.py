"""DevXKit-owned reusable skill distribution contracts."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.assets import skills_root
from devxkit.main import app
from devxkit.skills.distribution import MANIFEST_NAME, _sync_skills_from, sync_devxkit_skills

runner = CliRunner()


def _write_skill(root: Path, skill_id: str, marker: str = "fixture") -> Path:
    directory = root / skill_id
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "SKILL.md").write_text(
        (
            f"---\nname: {skill_id}\ndescription: {marker}.\n---\n\n"
            f"# {skill_id}\n\n## When to use\n\nUse it.\n"
        ),
        encoding="utf-8",
    )
    return directory


def test_export_uses_only_packaged_devxkit_owned_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_dotfiles = tmp_path / "dotfiles"
    _write_skill(fake_dotfiles / "ai" / "assets" / "skills" / "devxkit", "not-canonical")
    monkeypatch.setenv("DEVXKIT_DOTFILES_ROOT", str(fake_dotfiles))
    target = tmp_path / "exported"

    result = sync_devxkit_skills(target)

    assert result.source == (skills_root() / "devxkit").resolve()
    assert {action.skill_id for action in result.actions} == {
        "devxkit-agent-flow",
        "devxkit-cursor-cost-policy",
        "devxkit-director-flow",
        "devxkit-gitnexus-recovery",
        "devxkit-playwright",
        "devxkit-pr-reporting",
        "devxkit-release",
        "devxkit-safe-stash",
        "devxkit-usage-observability",
    }
    assert not (target / "not-canonical").exists()
    assert all((target / action.skill_id / "SKILL.md").is_file() for action in result.actions)


def test_repeat_export_is_idempotent(tmp_path: Path) -> None:
    source = tmp_path / "source"
    _write_skill(source, "one")
    target = tmp_path / "target"

    first = _sync_skills_from(source, target)
    skill_mtime = (target / "one" / "SKILL.md").stat().st_mtime_ns
    manifest_mtime = (target / MANIFEST_NAME).stat().st_mtime_ns
    second = _sync_skills_from(source, target)

    assert [action.status for action in first.actions] == ["created"]
    assert [action.status for action in second.actions] == ["unchanged"]
    assert (target / "one" / "SKILL.md").stat().st_mtime_ns == skill_mtime
    assert (target / MANIFEST_NAME).stat().st_mtime_ns == manifest_mtime
    manifest = json.loads((target / MANIFEST_NAME).read_text(encoding="utf-8"))
    assert manifest["owner"] == "devxkit"
    assert set(manifest["skills"]) == {"one"}


def test_managed_skill_updates_but_local_modification_is_diagnostic(tmp_path: Path) -> None:
    source = tmp_path / "source"
    _write_skill(source, "one", "version one")
    target = tmp_path / "target"
    _sync_skills_from(source, target)

    _write_skill(source, "one", "version two")
    updated = _sync_skills_from(source, target)
    assert [action.status for action in updated.actions] == ["updated"]
    assert "version two" in (target / "one" / "SKILL.md").read_text(encoding="utf-8")

    (target / "one" / "SKILL.md").write_text("local edit\n", encoding="utf-8")
    diagnostic = _sync_skills_from(source, target, dry_run=True)
    assert [action.status for action in diagnostic.actions] == ["conflict"]
    assert diagnostic.has_conflicts is True


def test_retired_managed_skill_is_removed_without_touching_unrelated_skills(tmp_path: Path) -> None:
    source = tmp_path / "source"
    _write_skill(source, "one")
    _write_skill(source, "retired")
    target = tmp_path / "target"
    _sync_skills_from(source, target)
    _write_skill(target, "unrelated")
    retired_source = source / "retired"
    (retired_source / "SKILL.md").unlink()
    retired_source.rmdir()

    result = _sync_skills_from(source, target)

    assert (
        next(action for action in result.actions if action.skill_id == "retired").status
        == "removed"
    )
    assert not (target / "retired").exists()
    assert (target / "unrelated" / "SKILL.md").is_file()


def test_dry_run_reports_actions_without_writing(tmp_path: Path) -> None:
    source = tmp_path / "source"
    _write_skill(source, "one")
    target = tmp_path / "target"

    result = _sync_skills_from(source, target, dry_run=True)

    assert [action.status for action in result.actions] == ["created"]
    assert not target.exists()


def test_cli_install_and_export_are_deterministic_and_diagnostic(tmp_path: Path) -> None:
    install_target = tmp_path / "installed"
    first = runner.invoke(
        app,
        ["skills", "install", "--target", str(install_target), "--json"],
    )
    repeated = runner.invoke(
        app,
        ["skills", "install", "--target", str(install_target), "--json"],
    )
    export_target = tmp_path / "exported"
    exported = runner.invoke(app, ["skills", "export", str(export_target), "--json"])

    assert first.exit_code == 0
    assert repeated.exit_code == 0
    assert exported.exit_code == 0
    assert {item["status"] for item in json.loads(first.stdout)["actions"]} == {"created"}
    assert {item["status"] for item in json.loads(repeated.stdout)["actions"]} == {"unchanged"}
    assert json.loads(exported.stdout)["target"] == str(export_target.resolve())
    # Both entry points must ship the exact packaged operational skill, including
    # any supporting resources, rather than a stale workstation policy copy.
    source = skills_root() / "devxkit" / "devxkit-agent-flow"
    for original in source.rglob("*"):
        if original.is_file():
            relative = original.relative_to(source)
            expected = original.read_bytes()
            assert (install_target / "devxkit-agent-flow" / relative).read_bytes() == expected
            assert (export_target / "devxkit-agent-flow" / relative).read_bytes() == expected


def test_cli_refuses_unmanaged_collision(tmp_path: Path) -> None:
    target = tmp_path / "target"
    collision = target / "devxkit-agent-flow"
    collision.mkdir(parents=True)
    (collision / "SKILL.md").write_text("local version\n", encoding="utf-8")

    result = runner.invoke(app, ["skills", "export", str(target)])

    assert result.exit_code == 1
    assert "CONFLICT devxkit-agent-flow" in result.stdout
    assert "unmanaged destination differs" in result.stdout
    assert "blocked (no changes applied)" in result.stdout
    assert not (target / MANIFEST_NAME).exists()
