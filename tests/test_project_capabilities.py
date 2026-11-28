from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.main import app
from devxkit.project_capabilities import collect_dependency_names, detect_capabilities

runner = CliRunner()

SECRET_MARKERS = (
    "super-secret-password",
    "ghp_super_secret_token_value",
    "postgresql://user:password@localhost:5432/app",
    "must-not-leak",
    "admin:secret@localhost",
)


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


def _assert_capabilities_section(output: str) -> None:
    assert "Capabilities (read-only detection)" in output


def test_capabilities_minimal_project_only_contract(tmp_path: Path) -> None:
    (tmp_path / ".project.toml").write_text(_minimal_project_toml(), encoding="utf-8")

    results = detect_capabilities(tmp_path)
    messages = {result.message for result in results}

    assert "Python project: not detected" in messages
    assert "Docker Compose: not detected" in messages
    assert "Agent entrypoint: not detected" in messages
    assert "FastAPI: not detected" in messages
    assert any(
        message.startswith(
            "Serena semantic coverage: Python detected; .serena/project.yml is missing"
        )
        for message in messages
    )


def test_capabilities_python_uv_fastapi(tmp_path: Path) -> None:
    (tmp_path / ".project.toml").write_text(_minimal_project_toml(), encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        """
[project]
name = "api"
dependencies = ["fastapi>=0.110", "uvicorn[standard]"]
""".strip()
        + "\n",
        encoding="utf-8",
    )
    (tmp_path / "uv.lock").write_text("# uv lock\n", encoding="utf-8")

    results = detect_capabilities(tmp_path)
    messages = {result.message for result in results}

    assert "Python project: detected (pyproject.toml)" in messages
    assert "uv project: detected (uv.lock)" in messages
    assert "FastAPI: detected (dependency: fastapi)" in messages


def test_capabilities_store_etl_like_project(tmp_path: Path) -> None:
    (tmp_path / ".project.toml").write_text(_minimal_project_toml(with_db=True), encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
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
    (tmp_path / "uv.lock").write_text("# uv lock\n", encoding="utf-8")
    (tmp_path / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
    (tmp_path / ".agents" / "skills" / "example").mkdir(parents=True)
    (tmp_path / ".agents" / "skills" / "example" / "SKILL.md").write_text(
        "# Skill\n",
        encoding="utf-8",
    )
    (tmp_path / "docs" / "db").mkdir(parents=True)
    for filename in ("snapshot.md", "erd.mmd", "issues.md"):
        (tmp_path / "docs" / "db" / filename).write_text(f"# {filename}\n", encoding="utf-8")

    results = detect_capabilities(tmp_path)
    messages = {result.message for result in results}

    assert "PostgreSQL contract: detected ([db].engine = postgresql)" in messages
    assert "DB docs: detected (docs/db/snapshot.md)" in messages
    assert "Docker Compose: detected (compose.yaml)" in messages
    assert "Agent entrypoint: detected (AGENTS.md)" in messages
    assert "Agent assets: detected (.agents/, .agents/skills/)" in messages
    assert "Dagster: detected (dependency: dagster)" in messages
    assert "Airflow: detected (dependency: apache-airflow)" in messages


def test_capabilities_airflow_detected_by_dags_directory(tmp_path: Path) -> None:
    (tmp_path / ".project.toml").write_text(_minimal_project_toml(), encoding="utf-8")
    (tmp_path / "dags").mkdir()
    (tmp_path / "dags" / "example.py").write_text("# airflow dag\n", encoding="utf-8")

    results = detect_capabilities(tmp_path)
    messages = {result.message for result in results}

    assert "Airflow: detected (dags/)" in messages


def test_collect_dependency_names_normalizes_version_and_extras() -> None:
    assert collect_dependency_names(Path("/nonexistent")) == set()


def test_collect_dependency_names_from_pyproject(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        """
[project]
dependencies = ["FastAPI>=0.100", "dagster[postgres]==1.7.0"]

[project.optional-dependencies]
dev = ["pytest>=8"]

[dependency-groups]
lint = ["ruff>=0.4"]

[tool.uv]
dev-dependencies = ["apache-airflow>=2.8"]
""".strip()
        + "\n",
        encoding="utf-8",
    )

    deps = collect_dependency_names(tmp_path)

    assert deps == {"fastapi", "dagster", "pytest", "ruff", "apache-airflow"}


def test_project_doctor_minimal_project_reports_capability_info(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / ".project.toml").write_text(_minimal_project_toml(), encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "doctor"])

    assert result.exit_code == 0
    _assert_capabilities_section(result.stdout)
    assert "INFO: Python project: not detected" in result.stdout
    assert "INFO: Docker Compose: not detected" in result.stdout
    assert "INFO: Agent entrypoint: not detected" in result.stdout
    assert "Result: PASS" in result.stdout
    assert "WARN: FastAPI" not in result.stdout


def test_project_doctor_python_uv_fastapi_integration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / ".project.toml").write_text(_minimal_project_toml(), encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        """
[project]
dependencies = ["fastapi>=0.110"]
""".strip()
        + "\n",
        encoding="utf-8",
    )
    (tmp_path / "uv.lock").write_text("# uv\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "doctor"])

    assert result.exit_code == 0
    assert "OK: Python project: detected (pyproject.toml)" in result.stdout
    assert "OK: uv project: detected (uv.lock)" in result.stdout
    assert "OK: FastAPI: detected (dependency: fastapi)" in result.stdout


def test_project_doctor_store_etl_like_integration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / ".project.toml").write_text(_minimal_project_toml(with_db=True), encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        """
[project]
dependencies = ["fastapi", "dagster", "apache-airflow"]
""".strip()
        + "\n",
        encoding="utf-8",
    )
    (tmp_path / "uv.lock").write_text("# uv\n", encoding="utf-8")
    (tmp_path / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
    (tmp_path / ".agents" / "skills" / "example" / "SKILL.md").parent.mkdir(parents=True)
    (tmp_path / ".agents" / "skills" / "example" / "SKILL.md").write_text(
        "# Skill\n", encoding="utf-8"
    )
    (tmp_path / "docs" / "db" / "snapshot.md").parent.mkdir(parents=True)
    (tmp_path / "docs" / "db" / "snapshot.md").write_text("# snapshot\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "doctor"])

    assert result.exit_code == 0
    assert "OK: PostgreSQL contract: detected ([db].engine = postgresql)" in result.stdout
    assert "OK: DB docs: detected (docs/db/snapshot.md)" in result.stdout
    assert "OK: Docker Compose: detected (compose.yaml)" in result.stdout
    assert "OK: Agent entrypoint: detected (AGENTS.md)" in result.stdout
    assert "OK: Agent assets: detected (.agents/, .agents/skills/)" in result.stdout
    assert "OK: Dagster: detected (dependency: dagster)" in result.stdout
    assert "OK: Airflow: detected (dependency: apache-airflow)" in result.stdout
    assert "Result: PASS" in result.stdout


def test_project_doctor_airflow_by_dags_directory_integration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / ".project.toml").write_text(_minimal_project_toml(), encoding="utf-8")
    (tmp_path / "dags").mkdir()
    (tmp_path / "dags" / "example.py").write_text("# dag\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "doctor"])

    assert result.exit_code == 0
    assert "OK: Airflow: detected (dags/)" in result.stdout


def test_project_doctor_capabilities_with_database_url_do_not_leak_secret(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / ".project.toml").write_text(_minimal_project_toml(with_db=True), encoding="utf-8")
    monkeypatch.setenv("DATABASE_URL", "postgresql://admin:secret@localhost/db")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "doctor"])

    assert result.exit_code == 0
    assert "OK: DATABASE_URL: set (value not shown)" in result.stdout
    _assert_no_secrets(result.stdout)


def test_project_doctor_missing_capabilities_are_info_not_warn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / ".project.toml").write_text(_minimal_project_toml(), encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "doctor"])

    assert result.exit_code == 0
    assert "INFO: FastAPI: not detected" in result.stdout
    assert "INFO: Dagster: not detected" in result.stdout
    assert "INFO: Airflow: not detected" in result.stdout
    assert "WARN: FastAPI" not in result.stdout
    assert "WARN: Dagster" not in result.stdout
    assert "WARN: Airflow" not in result.stdout
    assert "Result: PASS" in result.stdout
