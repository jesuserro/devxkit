from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.context.build import build_context
from devxkit.main import app

runner = CliRunner()


@pytest.fixture(autouse=True)
def stable_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("devxkit.context.build.detect_active_profile", lambda: None)


def _minimal_project(root: Path) -> None:
    (root / "README.md").write_text("# Demo\n", encoding="utf-8")
    (root / ".env").write_text("SECRET=must-not-appear\n", encoding="utf-8")
    (root / "secrets.sops.yaml").write_text("token: ENC[...]\n", encoding="utf-8")


def test_context_build_generates_agent_md(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _minimal_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["context", "build"])

    assert result.exit_code == 0
    agent = (tmp_path / ".agents" / "context" / "agent.md").read_text(encoding="utf-8")
    assert "# Agent context" in agent
    assert "Start with README.md." in agent


def test_context_build_generates_commands_md(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["context", "build"])

    assert result.exit_code == 0
    commands = (tmp_path / ".agents" / "context" / "commands.md").read_text(encoding="utf-8")
    assert "# Commands" in commands
    assert "devxkit context build --dry-run" in commands


def test_readme_lists_agent_and_commands_md(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["context", "build"])

    assert result.exit_code == 0
    readme = (tmp_path / ".agents" / "context" / "README.md").read_text(encoding="utf-8")
    assert "`agent.md`" in readme
    assert "`commands.md`" in readme
    assert "## Recommended reading order" in readme
    assert "1. `context.json`" in readme
    assert "2. `README.md`" in readme
    assert "3. `agent.md`" in readme


def test_agent_md_contains_safety_rules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _minimal_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    runner.invoke(app, ["context", "build"])
    agent = (tmp_path / ".agents" / "context" / "agent.md").read_text(encoding="utf-8")

    assert "Do not run mutating commands unless explicitly instructed." in agent
    assert "Do not run Chezmoi apply." in agent
    assert "Do not run secrets commands that decrypt real secrets." in agent


def test_commands_md_without_makefile_does_not_invent_targets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    runner.invoke(app, ["context", "build"])
    commands = (tmp_path / ".agents" / "context" / "commands.md").read_text(encoding="utf-8")

    assert "No Makefile detected." in commands
    assert "`make test-ci`" not in commands


def test_commands_md_lists_safe_make_targets_when_present(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(tmp_path)
    (tmp_path / "Makefile").write_text(
        "test-ci:\n\t@true\nlint:\n\t@true\ninstall:\n\t@true\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    runner.invoke(app, ["context", "build"])
    commands = (tmp_path / ".agents" / "context" / "commands.md").read_text(encoding="utf-8")

    assert "`make test-ci`" in commands
    assert "`make lint`" in commands
    assert "### Project tests" in commands
    assert "### Project linting" in commands
    assert "`make install`" not in commands


def test_dry_run_lists_new_pack_files_without_writing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["context", "build", "--dry-run"])

    assert result.exit_code == 0
    assert ".agents/context/agent.md" in result.stdout
    assert ".agents/context/commands.md" in result.stdout
    assert not (tmp_path / ".agents").exists()


def test_context_pack_content_is_idempotent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    build_context(tmp_path)
    first_agent = (tmp_path / ".agents" / "context" / "agent.md").read_text(encoding="utf-8")
    first_commands = (tmp_path / ".agents" / "context" / "commands.md").read_text(encoding="utf-8")

    build_context(tmp_path)
    second_agent = (tmp_path / ".agents" / "context" / "agent.md").read_text(encoding="utf-8")
    second_commands = (tmp_path / ".agents" / "context" / "commands.md").read_text(encoding="utf-8")

    assert first_agent == second_agent
    assert first_commands == second_commands


def test_new_pack_files_do_not_contain_secrets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    runner.invoke(app, ["context", "build"])
    combined = (tmp_path / ".agents" / "context" / "agent.md").read_text(encoding="utf-8") + (
        tmp_path / ".agents" / "context" / "commands.md"
    ).read_text(encoding="utf-8")

    assert "must-not-appear" not in combined
    assert "ENC[...]" not in combined
    assert "Generated at:" not in combined
