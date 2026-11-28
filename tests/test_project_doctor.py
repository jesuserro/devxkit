import json
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.main import app
from devxkit.serena_reload import RELOAD_WARNING

runner = CliRunner()

SECRET_MARKERS = (
    "super-secret-password",
    "ghp_super_secret_token_value",
    "postgresql://user:password@localhost:5432/app",
    "must-not-leak",
)

MAKEFILE_SNIPPET = """
DOTFILES_ROOT ?= $(HOME)/dotfiles
DEVXKIT ?= uv run --project $(DOTFILES_ROOT)/tools/devxkit devxkit

.PHONY: agent-context db-snapshot devxkit-doctor

agent-context:
\t$(DEVXKIT) context build

db-snapshot:
\t$(DEVXKIT) db snapshot

devxkit-doctor:
\t$(DEVXKIT) project doctor
""".strip()


def _minimal_project_toml(name: str = "example", *, with_db: bool = False) -> str:
    content = f"""
[project]
name = "{name}"
type = "python"
""".strip()
    if with_db:
        content += """

[db]
engine = "postgresql"
url_env = "DATABASE_URL"
schemas = ["public"]
docs_output_dir = "docs/db"
"""
    return content + "\n"


def _assert_no_secrets(output: str) -> None:
    for marker in SECRET_MARKERS:
        assert marker not in output


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
    )


def _write_serena_contract(root: Path) -> None:
    (root / ".serena").mkdir()
    (root / ".serena" / "project.yml").write_text(
        "language_servers:\n- python\n",
        encoding="utf-8",
    )


def test_project_doctor_without_project_toml_exits_zero(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "doctor"])

    assert result.exit_code == 0
    assert "WARN: .project.toml: missing" in result.stdout
    assert "Result: PASS" in result.stdout
    _assert_no_secrets(result.stdout)


def test_project_doctor_valid_minimal_project_toml(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / ".project.toml").write_text(_minimal_project_toml(), encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "doctor"])

    assert result.exit_code == 0
    assert "OK: .project.toml: present" in result.stdout
    assert "OK: [project].name: present" in result.stdout
    assert "WARN: [db]: missing" in result.stdout
    assert "Result: PASS" in result.stdout


def test_project_doctor_reports_missing_serena_python_coverage(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\nname='api'\n", encoding="utf-8")
    (tmp_path / ".serena").mkdir()
    (tmp_path / ".serena" / "project.yml").write_text(
        "language_servers:\n- typescript\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "doctor"])

    assert result.exit_code == 0
    assert "WARN: Serena semantic coverage: Python semantic coverage missing" in result.stdout
    assert "Serena configuration remains project-specific" in result.stdout


def test_project_doctor_reports_serena_reload_warning(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / ".project.toml").write_text(_minimal_project_toml(), encoding="utf-8")
    monkeypatch.setattr("devxkit.project.serena_reload_warning", lambda _root: RELOAD_WARNING)
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "doctor"])

    assert result.exit_code == 0
    assert f"WARN: {RELOAD_WARNING}" in result.stdout


def test_project_doctor_reports_serena_contract_ignored_by_git_info_exclude(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _git(tmp_path, "init", "--quiet")
    _write_serena_contract(tmp_path)
    exclude = tmp_path / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    exclude.write_text(".serena/project.yml\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "doctor"])

    assert result.exit_code == 0
    assert "WARN: Serena Git trackability:" in result.stdout
    assert ".serena/project.yml is untracked and ignored" in result.stdout
    assert ".git/info/exclude:1:.serena/project.yml" in result.stdout
    assert "remove or negate this Git ignore rule" in result.stdout


def test_project_doctor_reports_serena_contract_ignored_by_repository_gitignore(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _git(tmp_path, "init", "--quiet")
    _write_serena_contract(tmp_path)
    (tmp_path / ".gitignore").write_text(".serena/project.yml\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "doctor"])

    assert result.exit_code == 0
    assert "WARN: Serena Git trackability:" in result.stdout
    assert ".gitignore:1:.serena/project.yml" in result.stdout


def test_project_doctor_does_not_warn_for_tracked_ignored_serena_contract(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _git(tmp_path, "init", "--quiet")
    _write_serena_contract(tmp_path)
    _git(tmp_path, "add", ".serena/project.yml")
    (tmp_path / ".gitignore").write_text(".serena/project.yml\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "doctor"])

    assert result.exit_code == 0
    assert "WARN: Serena Git trackability:" not in result.stdout


def test_project_doctor_does_not_warn_for_non_ignored_serena_contract(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _git(tmp_path, "init", "--quiet")
    _write_serena_contract(tmp_path)
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "doctor"])

    assert result.exit_code == 0
    assert "WARN: Serena Git trackability:" not in result.stdout


def test_project_doctor_serena_trackability_degrades_outside_git_worktree(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    _write_serena_contract(tmp_path)
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "doctor"])

    assert result.exit_code == 0
    assert "WARN: Serena Git trackability:" not in result.stdout


def test_project_doctor_without_db_section_reports_not_configured(
    tmp_path: Path,
    monkeypatch,
) -> None:
    (tmp_path / ".project.toml").write_text(_minimal_project_toml(), encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "doctor"])

    assert result.exit_code == 0
    assert "WARN: [db]: missing (DB snapshot not configured)" in result.stdout


def test_project_doctor_db_without_env_var_warns(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / ".project.toml").write_text(
        _minimal_project_toml(with_db=True),
        encoding="utf-8",
    )
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "doctor"])

    assert result.exit_code == 0
    assert "WARN: DATABASE_URL: missing or empty" in result.stdout
    assert "WARN: db snapshot: not ready until env var is set" in result.stdout
    _assert_no_secrets(result.stdout)


def test_project_doctor_db_with_env_set_does_not_print_value(
    tmp_path: Path,
    monkeypatch,
) -> None:
    (tmp_path / ".project.toml").write_text(
        _minimal_project_toml(with_db=True),
        encoding="utf-8",
    )
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:must-not-leak@localhost:5432/app")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "doctor"])

    assert result.exit_code == 0
    assert "OK: DATABASE_URL: set (value not shown)" in result.stdout
    assert "OK: db snapshot: ready (connection not tested)" in result.stdout
    _assert_no_secrets(result.stdout)


def test_project_doctor_invalid_toml_exits_non_zero(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / ".project.toml").write_text("[project\nname = broken\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "doctor"])

    assert result.exit_code == 1
    assert "ERROR: .project.toml: invalid TOML" in result.stdout
    assert "Result: FAIL" in result.stdout


def test_project_doctor_missing_project_name_warns(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / ".project.toml").write_text('[project]\ntype = "python"\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "doctor"])

    assert result.exit_code == 0
    assert "WARN: [project].name: missing" in result.stdout


def test_project_doctor_detects_makefile_adoption_targets(
    tmp_path: Path,
    monkeypatch,
) -> None:
    (tmp_path / ".project.toml").write_text(_minimal_project_toml(), encoding="utf-8")
    (tmp_path / "Makefile").write_text(MAKEFILE_SNIPPET + "\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "doctor"])

    assert result.exit_code == 0
    for target in ("agent-context", "db-snapshot", "devxkit-doctor"):
        assert f"OK: Make target {target}: present" in result.stdout


def test_project_doctor_detects_targets_in_first_level_included_fragment(
    tmp_path: Path,
    monkeypatch,
) -> None:
    (tmp_path / "tools" / "mk").mkdir(parents=True)
    (tmp_path / ".project.toml").write_text(_minimal_project_toml(), encoding="utf-8")
    (tmp_path / "Makefile").write_text("include tools/mk/devxkit.mk\n", encoding="utf-8")
    (tmp_path / "tools" / "mk" / "devxkit.mk").write_text(MAKEFILE_SNIPPET + "\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "doctor"])

    assert result.exit_code == 0
    for target in ("agent-context", "db-snapshot", "devxkit-doctor"):
        assert f"OK: Make target {target}: present" in result.stdout


def test_project_doctor_survives_missing_included_make_fragment(
    tmp_path: Path,
    monkeypatch,
) -> None:
    (tmp_path / ".project.toml").write_text(_minimal_project_toml(), encoding="utf-8")
    (tmp_path / "Makefile").write_text(
        "include tools/mk/missing.mk\n\nlocal-target:\n\t@true\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "doctor"])

    assert result.exit_code == 0
    assert "INFO: Make devxkit targets: not configured (optional)" in result.stdout
    assert "WARN: Make target" not in result.stdout
    assert "Result: PASS" in result.stdout


def test_project_doctor_without_makefile_reports_optional_info(
    tmp_path: Path,
    monkeypatch,
) -> None:
    (tmp_path / ".project.toml").write_text(_minimal_project_toml(), encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "doctor"])

    assert result.exit_code == 0
    assert "INFO: Makefile: not present (optional)" in result.stdout
    assert "WARN: Make target" not in result.stdout
    assert "Result: PASS" in result.stdout


def test_project_doctor_without_make_devxkit_targets_passes_without_make_warnings(
    tmp_path: Path,
    monkeypatch,
) -> None:
    (tmp_path / ".project.toml").write_text(_minimal_project_toml(), encoding="utf-8")
    (tmp_path / "Makefile").write_text("test:\n\t@true\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "doctor"])

    assert result.exit_code == 0
    assert "INFO: Make devxkit targets: not configured (optional)" in result.stdout
    assert "WARN: Make target" not in result.stdout
    assert "Result: PASS" in result.stdout


def test_project_doctor_does_not_read_make_includes_outside_project_root(
    tmp_path: Path,
    monkeypatch,
) -> None:
    outside = tmp_path.parent / "outside-devxkit.mk"
    outside.write_text("agent-context:\n\t@true\n", encoding="utf-8")
    (tmp_path / ".project.toml").write_text(_minimal_project_toml(), encoding="utf-8")
    (tmp_path / "Makefile").write_text(
        f"include ../{outside.name}\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "doctor"])

    assert result.exit_code == 0
    assert "INFO: Make devxkit targets: not configured (optional)" in result.stdout
    _assert_no_secrets(result.stdout)


def test_project_doctor_detects_gitignore_for_agents_context(
    tmp_path: Path,
    monkeypatch,
) -> None:
    (tmp_path / ".project.toml").write_text(_minimal_project_toml(), encoding="utf-8")
    (tmp_path / ".gitignore").write_text(".agents/context/\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "doctor"])

    assert result.exit_code == 0
    assert "OK: .agents/context gitignore: present" in result.stdout


def test_project_doctor_detects_gitignore_for_legacy_agent_context_when_configured(
    tmp_path: Path,
    monkeypatch,
) -> None:
    (tmp_path / ".project.toml").write_text(
        _minimal_project_toml() + '\n[context]\noutput_dir = ".agent/context"\n',
        encoding="utf-8",
    )
    (tmp_path / ".gitignore").write_text(".agent/context/\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "doctor"])

    assert result.exit_code == 0
    assert "OK: .agent/context gitignore: present" in result.stdout


def test_standalone_devxkit_project_make_include_exists(dotfiles_root: Path) -> None:
    makefile = dotfiles_root / "mk" / "devxkit-project.mk"
    assert makefile.is_file()
    content = makefile.read_text(encoding="utf-8")
    assert "DEVXKIT ?= devxkit" in content
    for target in ("agent-context", "db-snapshot", "devxkit-doctor"):
        assert f"{target}:" in content
    assert "context build" in content
    assert "db snapshot" in content
    assert "project doctor" in content


def test_adoption_docs_do_not_recommend_ignoring_all_agents(dotfiles_root: Path) -> None:
    adoption_doc = (dotfiles_root / "docs" / "project-adoption.md").read_text(encoding="utf-8")
    assert ".agents/context/" in adoption_doc
    assert "Do not ignore" in adoption_doc


def test_project_contract_discovery_uses_project_toml_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / ".devxkit.toml").write_text("[project]\nname = 'wrong'\n", encoding="utf-8")
    (tmp_path / "project.toml").write_text("[project]\nname = 'wrong'\n", encoding="utf-8")
    (tmp_path / ".project.toml").write_text(
        _minimal_project_toml(name="canonical"), encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "doctor"])

    assert result.exit_code == 0
    assert "OK: .project.toml: present" in result.stdout


def test_project_doctor_never_prints_env_or_secret_values(
    tmp_path: Path,
    monkeypatch,
) -> None:
    (tmp_path / ".project.toml").write_text(
        _minimal_project_toml(with_db=True),
        encoding="utf-8",
    )
    (tmp_path / ".env").write_text("PASSWORD=super-secret-password\n", encoding="utf-8")
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:must-not-leak@localhost:5432/app")
    monkeypatch.setenv("GH_TOKEN", "ghp_super_secret_token_value")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "doctor"])

    assert result.exit_code == 0
    _assert_no_secrets(result.stdout)


@pytest.fixture
def dotfiles_root() -> Path:
    return Path(__file__).resolve().parents[1]


def test_adoption_simulation_from_templates(
    tmp_path: Path,
    monkeypatch,
    dotfiles_root: Path,
) -> None:
    template_toml = dotfiles_root / "templates" / "project" / ".project.toml"
    central_make = dotfiles_root / "mk" / "devxkit-project.mk"
    assert template_toml.is_file()
    assert central_make.is_file()

    (tmp_path / ".project.toml").write_text(
        template_toml.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (tmp_path / "mk").mkdir()
    (tmp_path / "mk" / "devxkit-project.mk").write_text(
        central_make.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (tmp_path / "Makefile").write_text("include mk/devxkit-project.mk\n", encoding="utf-8")
    (tmp_path / ".gitignore").write_text(".agents/context/\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "doctor"])

    assert result.exit_code == 0
    assert "OK: [project].name: present" in result.stdout
    assert "OK: Make target agent-context: present" in result.stdout
    assert "OK: .agents/context gitignore: present" in result.stdout
    assert "WARN: DATABASE_URL: missing or empty" in result.stdout
    assert "Result: PASS" in result.stdout


def test_project_summary_without_inventory_exits_usage(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("DEVXKIT_REPOS_FILE", raising=False)
    monkeypatch.delenv("DEVX_REPOS_FILE", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "summary"])

    assert result.exit_code == 2
    assert "repository inventory not found" in result.stderr
    assert "repositories are never discovered" in result.stderr


def test_project_summary_reports_cross_project_health(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inventory = tmp_path / "repos.toml"
    good = tmp_path / "good"
    bad = tmp_path / "bad"
    missing = tmp_path / "missing"
    good.mkdir()
    bad.mkdir()
    (good / ".project.toml").write_text(_minimal_project_toml(), encoding="utf-8")
    (bad / ".project.toml").write_text("[project\nname = broken\n", encoding="utf-8")
    inventory.write_text(
        'schema_version = 1\n\n[[repos]]\nname = "good"\npath = "good"\n\n'
        '[[repos]]\nname = "bad"\npath = "bad"\n\n'
        f'[[repos]]\nname = "missing"\npath = "{missing}"\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "summary", "--inventory", str(inventory)])

    assert result.exit_code == 1
    assert "devxkit project summary (read-only)" in result.stdout
    assert "PASS good" in result.stdout
    assert "FAIL bad" in result.stdout
    assert "FAIL missing" in result.stdout
    assert "Repos: 3  PASS=1  FAIL=2" in result.stdout


def test_project_summary_json_contract(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    inventory = tmp_path / "repos.toml"
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".project.toml").write_text(_minimal_project_toml(), encoding="utf-8")
    inventory.write_text(
        'schema_version = 1\n\n[[repos]]\nname = "repo"\npath = "repo"\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "summary", "--inventory", str(inventory), "--json"])

    assert result.exit_code == 0
    data = json.loads(result.stdout)
    assert data["schema_version"] == 1
    assert data["generator"] == "devxkit project summary"
    assert data["aggregate"] == {"total": 1, "pass": 1, "fail": 0, "warnings": 2, "errors": 0}
    assert data["repos"][0]["name"] == "repo"
    assert data["repos"][0]["result"] == "PASS"
