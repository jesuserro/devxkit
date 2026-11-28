from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.main import app
from tests.backend_mock import is_full_backend_call, is_summary_backend_call, patch_make_backend
from tests.cli_assertions import assert_command_options

runner = CliRunner()

WRAPPER_COMMANDS = [
    ("secrets", "check"),
    ("mise", "check"),
    ("update", "--check"),
    ("install", "--check"),
    ("test", "fast"),
]


def _valid_dotfiles_root(tmp_path: Path) -> Path:
    root = tmp_path / "dotfiles"
    (root / "scripts").mkdir(parents=True)
    profile_script = root / "scripts" / "profile-current.sh"
    profile_script.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    profile_script.chmod(0o700)
    (root / "Makefile").touch()
    return root


def _invoke(root: Path, *args: str):
    return runner.invoke(app, ["dotfiles", *args], env={"DEVXKIT_DOTFILES_ROOT": str(root)})


@pytest.mark.parametrize("command", WRAPPER_COMMANDS)
def test_delegated_wrapper_help_shows_full(command: tuple[str, ...]) -> None:
    result = runner.invoke(app, ["dotfiles", *command, "--help"])
    command_path = tuple(part for part in command if not part.startswith("--"))

    assert result.exit_code == 0
    assert_command_options(app, ("dotfiles", *command_path), includes=("--full",))


@pytest.mark.parametrize("command", WRAPPER_COMMANDS)
def test_summary_hides_success_backend_output(monkeypatch, tmp_path: Path, command) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = patch_make_backend(monkeypatch)

    result = _invoke(root, *command)

    assert result.exit_code == 0
    assert "OK    Backend completed: make " in result.stdout
    assert "exit_code: 0" in result.stdout
    assert "output: hidden; use --full to show backend output" in result.stdout
    assert "backend stdout sentinel" not in result.stdout
    assert "backend stderr sentinel" not in result.stderr
    assert is_summary_backend_call(calls[0][1])
    assert calls[0][1]["shell"] is False


@pytest.mark.parametrize("command", WRAPPER_COMMANDS)
def test_full_preserves_backend_stdout_and_stderr(monkeypatch, tmp_path: Path, command) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = patch_make_backend(monkeypatch)

    result = _invoke(root, *command, "--full")

    assert result.exit_code == 0
    assert "backend stdout sentinel" in result.stdout
    assert "backend stderr sentinel" in result.stderr
    assert "Backend completed" not in result.stdout
    assert is_full_backend_call(calls[0][1])


def test_summary_failure_shows_exit_code_and_limited_tail(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    backend_output = "".join(f"diagnostic line {number}\n" for number in range(1, 46))
    patch_make_backend(
        monkeypatch, stdout=backend_output, stderr="final stderr diagnostic\n", returncode=7
    )

    result = _invoke(root, "mise", "check")

    assert result.exit_code == 7
    assert "FAIL  Backend failed: make mise-check" in result.stderr
    assert "exit_code: 7" in result.stderr
    assert "Last 40 output lines:" in result.stderr
    assert "diagnostic line 1\n" not in result.stderr
    assert "diagnostic line 7" in result.stderr
    assert "diagnostic line 45" in result.stderr
    assert "final stderr diagnostic" in result.stderr


def test_summary_success_does_not_use_subprocess_run_capture(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = patch_make_backend(monkeypatch)

    result = _invoke(root, "mise", "check")

    assert result.exit_code == 0
    assert is_summary_backend_call(calls[0][1])
    assert calls[0][1].get("capture_output") is not True


def test_summary_failure_tail_is_bounded_to_default_limit(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    line_count = 200
    backend_output = "".join(f"line {number}\n" for number in range(1, line_count + 1))
    patch_make_backend(monkeypatch, stdout=backend_output, stderr="", returncode=3)

    result = _invoke(root, "mise", "check")

    assert result.exit_code == 3
    tail_lines = [
        line.removeprefix("      ")
        for line in result.stderr.splitlines()
        if line.startswith("      line ")
    ]
    assert "line 1" not in tail_lines
    assert "line 160" not in tail_lines
    assert "line 161" in tail_lines
    assert "line 200" in tail_lines
    assert len(tail_lines) == 40


def test_summary_success_scans_warnings_without_storing_full_output(
    monkeypatch, tmp_path: Path
) -> None:
    root = _valid_dotfiles_root(tmp_path)
    early_warning = "PASS_WITH_WARNINGS\n"
    verbose_output = "".join(f"filler line {number}\n" for number in range(1, 101))
    patch_make_backend(monkeypatch, stdout=f"{early_warning}{verbose_output}")

    result = _invoke(root, "mise", "check")

    assert result.exit_code == 0
    assert "WARN  Backend completed with warnings: make mise-check" in result.stdout
    assert "filler line 1" not in result.stdout


def test_secrets_strict_full_preserves_environment(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = patch_make_backend(monkeypatch)

    result = _invoke(root, "secrets", "check", "--strict", "--full")

    assert result.exit_code == 0
    assert calls[0][1]["env"]["STRICT"] == "1"
    assert "MCP_SECRETS_STRICT" not in calls[0][1]["env"]
    assert is_full_backend_call(calls[0][1])


def test_test_fast_full_preserves_virtualenv_isolation(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    virtualenv = tmp_path / "devxkit-venv"
    monkeypatch.setenv("VIRTUAL_ENV", str(virtualenv))
    monkeypatch.setenv("PATH", f"{virtualenv}/bin:/usr/bin:/bin")
    calls = patch_make_backend(monkeypatch)

    result = _invoke(root, "test", "fast", "--full")

    assert result.exit_code == 0
    environment = calls[0][1]["env"]
    assert "VIRTUAL_ENV" not in environment
    assert environment["PATH"] == "/usr/bin:/bin"
    assert is_full_backend_call(calls[0][1])
