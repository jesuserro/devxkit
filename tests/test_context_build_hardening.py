from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.context.build import build_context
from devxkit.context.config import load_context_config
from devxkit.context.models import DEFAULT_CONTEXT_OUTPUT_DIR
from devxkit.main import app
from tests.cli_assertions import assert_command_options

runner = CliRunner()


def _minimal_project(root: Path) -> None:
    (root / "README.md").write_text("# Demo\n", encoding="utf-8")
    (root / ".env").write_text("SECRET=must-not-appear\n", encoding="utf-8")
    (root / "secrets.sops.yaml").write_text("token: ENC[...]\n", encoding="utf-8")


@pytest.fixture(autouse=True)
def stable_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("devxkit.context.build.detect_active_profile", lambda: None)


def test_context_help_shows_build() -> None:
    result = runner.invoke(app, ["context", "--help"])

    assert result.exit_code == 0
    assert "build" in result.stdout


def test_context_build_help_shows_project_root_and_dry_run() -> None:
    result = runner.invoke(app, ["context", "build", "--help"])

    assert result.exit_code == 0
    assert_command_options(app, ("context", "build"), includes=("--project-root", "--dry-run"))


def test_context_build_default_output_dir_is_agents_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    config = load_context_config(tmp_path)

    assert config.output_dir == (tmp_path / DEFAULT_CONTEXT_OUTPUT_DIR).resolve()


def test_context_build_honors_project_toml_output_dir_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(tmp_path)
    (tmp_path / ".project.toml").write_text(
        '[context]\noutput_dir = ".agent/context"\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    config = load_context_config(tmp_path)

    assert config.output_dir == (tmp_path / ".agent" / "context").resolve()


def test_context_build_project_root_option_uses_given_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "repo"
    nested = project / "src" / "pkg"
    nested.mkdir(parents=True)
    _minimal_project(project)
    monkeypatch.chdir(nested)

    result = runner.invoke(app, ["context", "build", "--project-root", str(project), "--dry-run"])

    assert result.exit_code == 0
    assert f"Project root: {project.resolve()}" in result.stdout
    assert ".agents/context/README.md" in result.stdout


def test_context_build_dry_run_does_not_create_output_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["context", "build", "--dry-run"])

    assert result.exit_code == 0
    assert "Would write" in result.stdout
    assert not (tmp_path / ".agents").exists()


def test_context_build_writes_expected_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["context", "build"])

    assert result.exit_code == 0
    context_dir = tmp_path / ".agents" / "context"
    assert (context_dir / "context.json").is_file()
    assert (context_dir / "README.md").is_file()
    assert (context_dir / "agent.md").is_file()
    assert (context_dir / "commands.md").is_file()
    assert (context_dir / "repo.md").is_file()
    assert (context_dir / "issues.md").is_file()
    assert (context_dir / "db" / "README.md").is_file()


def test_context_build_is_idempotent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    first = runner.invoke(app, ["context", "build"])
    second = runner.invoke(app, ["context", "build"])

    assert first.exit_code == 0
    assert second.exit_code == 0
    assert (tmp_path / ".agents" / "context" / "README.md").is_file()


def test_context_build_does_not_write_outside_project_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    result = build_context(tmp_path)

    for path in result.written:
        path.relative_to(tmp_path)


def test_context_build_rejects_output_dir_outside_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(tmp_path)
    (tmp_path / ".project.toml").write_text(
        '[context]\noutput_dir = "/tmp/outside-project"\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    config = load_context_config(tmp_path)

    assert config.output_dir == (tmp_path / DEFAULT_CONTEXT_OUTPUT_DIR).resolve()
    assert any("outside project" in warning for warning in config.warnings)


def test_context_build_dry_run_does_not_invoke_subprocess(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    def unexpected_subprocess(*_args, **_kwargs):
        raise AssertionError("dry-run must not invoke subprocess")

    monkeypatch.setattr("devxkit.context.build.subprocess.run", unexpected_subprocess)

    result = runner.invoke(app, ["context", "build", "--dry-run"])

    assert result.exit_code == 0


def test_context_build_does_not_read_secret_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(tmp_path)
    keys = tmp_path / ".config" / "sops" / "age"
    keys.mkdir(parents=True)
    (keys / "keys.txt").write_text("AGE-SECRET-KEY-LINE\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["context", "build"])

    assert result.exit_code == 0
    combined = "".join(
        path.read_text(encoding="utf-8")
        for path in (tmp_path / ".agents" / "context").rglob("*.md")
    )
    assert "must-not-appear" not in combined
    assert "AGE-SECRET-KEY-LINE" not in combined
    assert "ENC[...]" not in combined
