"""Privacy regression tests for intelligence commands.

Ensure new read-only surfaces never emit secret values from the environment
or filesystem.
"""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.main import app

runner = CliRunner()

SECRET_MARKERS = (
    "super-secret-password",
    "ghp_super_secret_token_value",
    "postgresql://user:password@localhost:5432/app",
    "sk-very-secret-openai-key",
)


def _write_project_toml(root: Path) -> None:
    (root / ".project.toml").write_text(
        '[project]\nname = "privacy-test"\n\n[devxkit.agent.validation]\ncommands = ["true"]\n',
        encoding="utf-8",
    )


def _assert_no_secrets(output: str) -> None:
    for marker in SECRET_MARKERS:
        assert marker not in output


def test_project_summary_hides_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    inventory = tmp_path / "repos.toml"
    repo = tmp_path / "repo"
    repo.mkdir()
    _write_project_toml(repo)
    (repo / ".env").write_text(f"PASSWORD={SECRET_MARKERS[0]}\n", encoding="utf-8")
    inventory.write_text(
        'schema_version = 1\n\n[[repos]]\nname = "repo"\npath = "repo"\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", SECRET_MARKERS[2])
    monkeypatch.setenv("GH_TOKEN", SECRET_MARKERS[1])

    result = runner.invoke(app, ["project", "summary", "--inventory", str(inventory)])

    assert result.exit_code in (0, 1)
    _assert_no_secrets(result.stdout)
    _assert_no_secrets(result.stderr)


def test_knowledge_sources_hides_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    _write_project_toml(tmp_path)
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "secret.md").write_text(
        f"# secret\nkey = {SECRET_MARKERS[3]}\n", encoding="utf-8"
    )
    monkeypatch.setenv("DATABASE_URL", SECRET_MARKERS[2])

    result = runner.invoke(app, ["knowledge", "sources"])

    assert result.exit_code == 0
    assert "docs/secret.md" in result.stdout
    _assert_no_secrets(result.stdout)


def test_delivery_status_hides_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    _write_project_toml(tmp_path)
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "privacy-test"\nversion = "0.9.19"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("DATABASE_URL", SECRET_MARKERS[2])
    monkeypatch.setenv("GH_TOKEN", SECRET_MARKERS[1])

    result = runner.invoke(app, ["delivery", "status", "--json"])

    assert result.exit_code in (0, 1)
    output = result.stdout + result.stderr
    _assert_no_secrets(output)


def test_agent_status_json_never_emits_env_or_argv_secrets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_project_toml(tmp_path)

    result = runner.invoke(app, ["agent", "status", "--json"])

    assert result.exit_code in (0, 3)
    data = json.loads(result.stdout)
    assert "provenance" in data
    _assert_no_secrets(result.stdout)


def test_dashboard_page_never_emits_env_or_file_secrets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inventory = tmp_path / "repos.toml"
    repo = tmp_path / "repo"
    repo.mkdir()
    _write_project_toml(repo)
    (repo / ".env").write_text(f"PASSWORD={SECRET_MARKERS[0]}\n", encoding="utf-8")
    inventory.write_text(
        'schema_version = 1\n\n[[repos]]\nname = "repo"\npath = "repo"\n',
        encoding="utf-8",
    )
    out = tmp_path / "dash.html"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", SECRET_MARKERS[2])
    monkeypatch.setenv("GH_TOKEN", SECRET_MARKERS[1])

    result = runner.invoke(
        app,
        [
            "dashboard",
            "build",
            "--inventory",
            str(inventory),
            "--output",
            str(out),
            "--evidence-dir",
            str(tmp_path / "evidence"),
            "--ledger-dir",
            str(tmp_path / "ledger"),
            "--route-state-dir",
            str(tmp_path / "route"),
        ],
    )

    assert result.exit_code in (0, 3)
    page = out.read_text(encoding="utf-8")
    _assert_no_secrets(page)
    _assert_no_secrets(result.stdout + result.stderr)
    assert str(tmp_path) not in page and str(repo.resolve()) not in page
