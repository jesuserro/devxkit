from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.context.inspect_structure import inspect_structure_result
from devxkit.main import app

runner = CliRunner()

SECRET_MARKERS = (
    "super-secret-password",
    "postgresql://admin:secret@localhost/db",
    "must-not-leak",
)


def _assert_no_secrets(text: str) -> None:
    for marker in SECRET_MARKERS:
        assert marker not in text


def _store_etl_like_project(root: Path) -> None:
    (root / ".git").mkdir()
    (root / ".project.toml").write_text(
        """
[project]
name = "store-etl"

[db]
engine = "postgresql"
url_env = "DATABASE_URL"
schemas = ["public"]
""".strip()
        + "\n",
        encoding="utf-8",
    )
    (root / "pyproject.toml").write_text(
        """
[project]
name = "store-etl"
dependencies = [
  "fastapi>=0.110",
  "dagster[postgres]>=1.7",
  "apache-airflow>=2.8",
]
""".strip()
        + "\n",
        encoding="utf-8",
    )
    (root / "uv.lock").write_text("# uv lock\n", encoding="utf-8")
    (root / "compose.yaml").write_text("services:\n  api:\n    build: .\n", encoding="utf-8")
    (root / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
    (root / ".agents" / "skills" / "example").mkdir(parents=True)
    (root / ".agents" / "skills" / "example" / "SKILL.md").write_text("# Skill\n", encoding="utf-8")
    (root / "docs" / "db").mkdir(parents=True)
    for filename in ("snapshot.md", "erd.mmd", "issues.md", "snapshot.json"):
        (root / "docs" / "db" / filename).write_text(f"# {filename}\n", encoding="utf-8")
    (root / "Makefile").write_text("test:\n\t@true\n", encoding="utf-8")
    (root / "tests").mkdir()


@pytest.fixture(autouse=True)
def stable_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("devxkit.context.build.detect_active_profile", lambda: "home")


def test_context_readme_includes_detected_capabilities(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _store_etl_like_project(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    result = runner.invoke(app, ["context", "build"])
    assert result.exit_code == 0

    context_dir = tmp_path / ".agents" / "context"
    readme = (context_dir / "README.md").read_text(encoding="utf-8")
    combined = readme + (context_dir / "issues.md").read_text(encoding="utf-8")

    assert "## Detected capabilities" in readme
    assert "FastAPI: detected" in readme
    assert "Docker Compose: detected" in readme
    assert "PostgreSQL contract: detected" in readme
    assert "DB docs: detected" in readme
    assert "Agent entrypoint: detected" in readme
    assert "Agent assets: detected" in readme
    assert "Dagster: detected" in readme
    assert "Airflow: detected" in readme
    _assert_no_secrets(combined)


def test_context_db_readme_points_to_canonical_docs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _store_etl_like_project(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    result = runner.invoke(app, ["context", "build"])
    assert result.exit_code == 0

    db_readme = (tmp_path / ".agents" / "context" / "db" / "README.md").read_text(encoding="utf-8")
    assert "Canonical versioned DB documentation lives in `docs/db/`." in db_readme
    assert "`docs/db/issues.md`" in db_readme
    assert "`docs/db/snapshot.md`" in db_readme
    assert "`docs/db/erd.mmd`" in db_readme
    assert "`docs/db/snapshot.json` for tooling" in db_readme
    _assert_no_secrets(db_readme)


def test_context_db_readme_without_canonical_docs_suggests_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / ".project.toml").write_text(
        """
[project]
name = "example"

[db]
engine = "postgresql"
url_env = "DATABASE_URL"
""".strip()
        + "\n",
        encoding="utf-8",
    )
    (tmp_path / "README.md").write_text("# Example\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    result = runner.invoke(app, ["context", "build"])
    assert result.exit_code == 0

    db_readme = (tmp_path / ".agents" / "context" / "db" / "README.md").read_text(encoding="utf-8")
    issues = (tmp_path / ".agents" / "context" / "issues.md").read_text(encoding="utf-8")
    combined = db_readme + issues

    assert "devxkit db snapshot" in db_readme
    assert "DB snapshot skipped" in issues
    assert "secret" not in combined.casefold()
    _assert_no_secrets(combined)


def test_context_readme_lists_only_detected_capabilities_for_minimal_repo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / ".project.toml").write_text("[project]\nname = 'minimal'\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("# Minimal\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["context", "build"])
    assert result.exit_code == 0

    readme = (tmp_path / ".agents" / "context" / "README.md").read_text(encoding="utf-8")
    issues = (tmp_path / ".agents" / "context" / "issues.md").read_text(encoding="utf-8")

    assert "## Detected capabilities" in readme
    assert "Python project: not detected" in readme
    assert "FastAPI: not detected" in readme
    assert "WARN: FastAPI" not in readme
    assert "WARN: Docker Compose" not in issues
    assert "WARN: Dagster" not in issues


def test_context_structure_still_excludes_generated_context_and_collapses_skills(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _store_etl_like_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["context", "build"])
    assert result.exit_code == 0

    structure = inspect_structure_result(
        tmp_path,
        tmp_path / ".agents" / "context",
        max_entries=50,
    ).rendered

    assert ".agents/context" not in structure
    assert ".agents/skills/" in structure
    assert ".agents/skills/example/SKILL.md" not in structure


def test_context_issues_points_to_capability_summaries_when_detected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _store_etl_like_project(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    result = runner.invoke(app, ["context", "build"])
    assert result.exit_code == 0

    issues = (tmp_path / ".agents" / "context" / "issues.md").read_text(encoding="utf-8")
    assert "## Related summaries" in issues
    assert "`fastapi.md`" in issues
    assert "`docker.md`" in issues
    assert "docs/db/" in issues
    assert "DB snapshot skipped" not in issues
