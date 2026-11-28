from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.db.introspect import DatabaseIntrospectionError
from devxkit.db.models import DatabaseSnapshot
from devxkit.main import app

runner = CliRunner()
CONTEXT_FILES = {
    "context.json",
    "README.md",
    "agent.md",
    "commands.md",
    "repo.md",
    "structure.md",
    "python.md",
    "tests.md",
    "make.md",
    "config.md",
    "issues.md",
}


@pytest.fixture(autouse=True)
def stable_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("devxkit.context.build.detect_active_profile", lambda: "home")


def _project(root: Path) -> None:
    (root / ".git").mkdir()
    (root / "README.md").write_text("# Example\n", encoding="utf-8")
    (root / "Makefile").write_text("test:\n\t@true\n", encoding="utf-8")
    (root / "pyproject.toml").write_text(
        "[tool.ruff]\nline-length = 100\n[tool.pytest.ini_options]\ntestpaths = ['tests']\n",
        encoding="utf-8",
    )
    (root / "tests").mkdir()


def _db_project_config(root: Path) -> None:
    (root / ".project.toml").write_text(
        """
[project]
name = "example"

[db]
engine = "postgresql"
url_env = "DATABASE_URL"
schemas = ["public"]
""".strip()
        + "\n",
        encoding="utf-8",
    )


def test_context_build_from_nested_directory_without_project_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(tmp_path)
    nested = tmp_path / "src" / "nested"
    nested.mkdir(parents=True)
    (tmp_path / ".env").write_text("PASSWORD=must-not-appear\n", encoding="utf-8")
    (tmp_path / "secret.sops.yaml").write_text("token: decrypted-value\n", encoding="utf-8")
    monkeypatch.chdir(nested)

    result = runner.invoke(app, ["context", "build"])

    assert result.exit_code == 0
    context_dir = tmp_path / ".agents" / "context"
    generated_files = {path.name for path in context_dir.iterdir() if path.is_file()}
    assert generated_files >= CONTEXT_FILES
    assert (context_dir / "db" / "README.md").is_file()
    assert not (tmp_path / "docs" / "db").exists()
    combined = result.stdout + "".join(
        path.read_text(encoding="utf-8") for path in context_dir.rglob("*.md")
    )
    assert "must-not-appear" not in combined
    assert "decrypted-value" not in combined
    assert ".project.toml is missing" in (context_dir / "issues.md").read_text()
    assert "DB snapshot skipped" in (context_dir / "issues.md").read_text()


def test_context_build_warns_when_database_environment_is_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(tmp_path)
    _db_project_config(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    result = runner.invoke(app, ["context", "build"])

    assert result.exit_code == 0
    issues = (tmp_path / ".agents/context/issues.md").read_text(encoding="utf-8")
    assert "DATABASE_URL" in issues
    assert "DB snapshot skipped" in issues


def test_context_build_writes_mocked_database_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(tmp_path)
    _db_project_config(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:test@example.invalid/db")
    monkeypatch.setattr(
        "devxkit.context.build.introspect_database",
        lambda **kwargs: DatabaseSnapshot("example", "postgresql", kwargs["generated_at"], ()),
    )

    result = runner.invoke(app, ["context", "build"])

    assert result.exit_code == 0
    db_dir = tmp_path / ".agents" / "context" / "db"
    for filename in ("snapshot.json", "snapshot.md", "erd.mmd", "issues.md"):
        assert (db_dir / filename).is_file()
        assert "must-not-appear" not in (db_dir / filename).read_text(encoding="utf-8")


def test_context_build_continues_when_database_snapshot_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(tmp_path)
    _db_project_config(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:test@example.invalid/db")

    def fail(**_kwargs) -> DatabaseSnapshot:
        raise DatabaseIntrospectionError("database connection or introspection failed")

    monkeypatch.setattr("devxkit.context.build.introspect_database", fail)

    result = runner.invoke(app, ["context", "build"])

    assert result.exit_code == 0
    issues = (tmp_path / ".agents/context/issues.md").read_text(encoding="utf-8")
    assert "DB snapshot failed" in issues
    assert "hidden" not in issues


def test_context_build_writes_hardened_index_static_summaries_and_issue_sections(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(tmp_path)
    (tmp_path / "app.py").write_text("app = FastAPI()\n", encoding="utf-8")
    (tmp_path / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (tmp_path / "compose.yml").write_text("services:\n  api:\n    build: .\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["context", "build"])

    assert result.exit_code == 0
    context_dir = tmp_path / ".agents" / "context"
    assert (context_dir / "fastapi.md").is_file()
    assert (context_dir / "docker.md").is_file()
    readme = (context_dir / "README.md").read_text(encoding="utf-8")
    assert "Generated at:" not in readme
    assert "Generated by: `devxkit context build`" in readme
    assert "`devxkit context build --dry-run`" in readme
    assert f"Project root: `{tmp_path}`" in readme
    assert "Active profile: home" in readme
    assert "Warnings:" in readme
    assert "DB snapshot status:" in readme
    assert "Safety summary" in readme
    assert "`fastapi.md`" in readme
    assert "`docker.md`" in readme
    issues = (context_dir / "issues.md").read_text(encoding="utf-8")
    assert "## Warnings" in issues
    assert "## Skipped" in issues
    assert "## Safety" in issues
    assert ".env values were not read" in issues
    assert "SOPS files were not decrypted" in issues
    assert "Docker was not executed" in issues


def test_structure_truncation_is_reported_in_context_issues(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(tmp_path)
    (tmp_path / ".project.toml").write_text(
        "[context.structure]\nmax_entries = 2\n", encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["context", "build"])

    assert result.exit_code == 0
    structure = (tmp_path / ".agents/context/structure.md").read_text(encoding="utf-8")
    issues = (tmp_path / ".agents/context/issues.md").read_text(encoding="utf-8")
    assert "Status: truncated" in structure
    assert "Structure output truncated" in issues


def test_context_build_honors_explicit_legacy_output_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(tmp_path)
    (tmp_path / ".project.toml").write_text(
        '[context]\noutput_dir = ".agent/context"\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["context", "build"])

    assert result.exit_code == 0
    assert (tmp_path / ".agent" / "context" / "README.md").is_file()
    assert not (tmp_path / ".agents" / "context").exists()


def test_invalid_optional_context_config_is_warning_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(tmp_path)
    (tmp_path / ".project.toml").write_text(
        '[context]\ninclude_docker = "yes"\n[context.structure]\nmax_depth = 0\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["context", "build"])

    assert result.exit_code == 0
    issues = (tmp_path / ".agents/context/issues.md").read_text(encoding="utf-8")
    assert "Invalid [context].include_docker" in issues
    assert "Invalid [context.structure].max_depth" in issues
