import json
import os
import stat
import subprocess
import sys
from pathlib import Path

from typer.testing import CliRunner

from devxkit.main import app

runner = CliRunner()


def _write_executable(path: Path, body: str = "exit 0") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _write_skill(directory: Path, *, slug: str, body: str | None = None) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    content = body or (
        f"---\nname: {slug}\ndescription: Fixture skill.\n---\n\n"
        f"# {slug.replace('-', ' ').title()}\n\n## When to Use\n\nUse it.\n"
    )
    (directory / "SKILL.md").write_text(content, encoding="utf-8")


def _fixture_env(tmp_path: Path) -> dict[str, str]:
    dotfiles = tmp_path / "dotfiles"
    project = tmp_path / "project"
    _write_executable(dotfiles / "scripts" / "profile-current.sh")
    (project / ".git").mkdir(parents=True)
    global_dir = dotfiles / "ai" / "assets" / "skills" / "ops" / "global-skill"
    _write_skill(global_dir, slug="global-skill")
    _write_skill(project / ".agents" / "skills" / "local-skill", slug="local-skill")
    env = os.environ.copy()
    env["DEVXKIT_DOTFILES_ROOT"] = str(dotfiles)
    env["PWD"] = str(project)
    return env


def _run_cli(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    project = Path(env["PWD"])
    return subprocess.run(
        [sys.executable, "-m", "devxkit.main", *args],
        check=False,
        capture_output=True,
        env=env,
        cwd=project,
        text=True,
    )


def test_skills_help_lists_subcommands(tmp_path: Path) -> None:
    env = _fixture_env(tmp_path)
    result = runner.invoke(app, ["skills", "--help"], env=env)

    assert result.exit_code == 0
    assert "list" in result.stdout
    assert "show" in result.stdout
    assert "doctor" in result.stdout
    assert "paths" in result.stdout
    assert "install" in result.stdout
    assert "export" in result.stdout


def test_skills_list_renders_table(tmp_path: Path) -> None:
    env = _fixture_env(tmp_path)
    result = _run_cli(env, "skills", "list")

    assert result.returncode == 0
    assert "global-skill" in result.stdout
    assert "local-skill" in result.stdout
    assert "Source" in result.stdout


def test_skills_list_json_has_no_content(tmp_path: Path) -> None:
    env = _fixture_env(tmp_path)
    result = _run_cli(env, "skills", "list", "--json")

    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert "skills" in payload
    assert all("content" not in item for item in payload["skills"])


def test_skills_list_source_filters(tmp_path: Path) -> None:
    env = _fixture_env(tmp_path)

    global_result = _run_cli(env, "skills", "list", "--source", "global")
    local_result = _run_cli(env, "skills", "list", "--source", "local")

    assert "global-skill" in global_result.stdout
    assert "local-skill" not in global_result.stdout
    assert "local-skill" in local_result.stdout
    assert "global-skill" not in local_result.stdout


def test_skills_show_prints_markdown(tmp_path: Path) -> None:
    env = _fixture_env(tmp_path)
    result = _run_cli(env, "skills", "show", "local-skill")

    assert result.returncode == 0
    assert "# Local Skill" in result.stdout


def test_skills_show_json_includes_content(tmp_path: Path) -> None:
    env = _fixture_env(tmp_path)
    result = _run_cli(env, "skills", "show", "local-skill", "--json")

    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload["skill"]["id"] == "local-skill"
    assert "content" in payload["skill"]


def test_skills_show_missing_exits_non_zero(tmp_path: Path) -> None:
    env = _fixture_env(tmp_path)
    result = _run_cli(env, "skills", "show", "missing-skill")

    assert result.returncode == 1
    assert "Skill not found" in result.stderr


def test_skills_doctor_ok_without_strict(tmp_path: Path) -> None:
    env = _fixture_env(tmp_path)
    result = _run_cli(env, "skills", "doctor")

    assert result.returncode == 0
    assert "Global skills path" in result.stdout


def test_skills_doctor_strict_fails_on_legacy(tmp_path: Path) -> None:
    dotfiles = tmp_path / "dotfiles"
    project = tmp_path / "project"
    _write_executable(dotfiles / "scripts" / "profile-current.sh")
    (project / ".git").mkdir(parents=True)
    _write_skill(project / ".agent" / "skills" / "legacy-skill", slug="legacy-skill")
    env = os.environ.copy()
    env["DEVXKIT_DOTFILES_ROOT"] = str(dotfiles)
    env["PWD"] = str(project)

    result = _run_cli(env, "skills", "doctor", "--strict")

    assert result.returncode == 1
    assert "Legacy .agent/skills" in result.stdout


def test_skills_paths_renders_roots(tmp_path: Path) -> None:
    env = _fixture_env(tmp_path)
    result = _run_cli(env, "skills", "paths")

    assert result.returncode == 0
    assert "Project root:" in result.stdout
    assert "Global skills:" in result.stdout


def test_top_level_help_lists_skills(tmp_path: Path) -> None:
    env = _fixture_env(tmp_path)
    result = runner.invoke(app, ["--help"], env=env)

    assert result.exit_code == 0
    assert "skills" in result.stdout
