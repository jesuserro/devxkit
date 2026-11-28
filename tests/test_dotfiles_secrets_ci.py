from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.main import app
from tests.backend_mock import is_full_backend_call, is_summary_backend_call, patch_make_backend
from tests.cli_assertions import assert_command_options

runner = CliRunner()

FORBIDDEN_BACKEND_TARGETS = {
    "install",
    "update",
    "mise-install",
    "apply",
    "init",
    "secrets-check",
}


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


def _mock_backend(
    monkeypatch,
    *,
    stdout: str = "backend stdout sentinel\n",
    stderr: str = "backend stderr sentinel\n",
    returncode: int = 0,
) -> list[tuple[list[str], dict]]:
    return patch_make_backend(
        monkeypatch,
        stdout=stdout,
        stderr=stderr,
        returncode=returncode,
    )


def test_secrets_check_help_shows_ci() -> None:
    result = runner.invoke(app, ["dotfiles", "secrets", "check", "--help"])

    assert result.exit_code == 0
    assert_command_options(app, ("dotfiles", "secrets", "check"), includes=("--ci",))


def test_secrets_check_ci_delegates_to_secrets_check_ci_target(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = _mock_backend(monkeypatch)

    result = _invoke(root, "secrets", "check", "--ci")

    assert result.exit_code == 0
    assert len(calls) == 1
    argv, kwargs = calls[0]
    assert argv == ["make", "secrets-check-ci"]
    assert kwargs["cwd"] == root.resolve()
    assert kwargs["shell"] is False


def test_secrets_check_ci_preserves_backend_failure_exit_code(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = _mock_backend(monkeypatch, returncode=11)

    result = _invoke(root, "secrets", "check", "--ci")

    assert result.exit_code == 11
    assert calls[0][0] == ["make", "secrets-check-ci"]


def test_secrets_check_ci_full_shows_complete_backend_output(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = _mock_backend(monkeypatch)

    result = _invoke(root, "secrets", "check", "--ci", "--full")

    assert result.exit_code == 0
    assert calls[0][0] == ["make", "secrets-check-ci"]
    assert is_full_backend_call(calls[0][1])


def test_secrets_check_ci_summary_hides_success_backend_output(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = _mock_backend(monkeypatch)

    result = _invoke(root, "secrets", "check", "--ci")

    assert result.exit_code == 0
    assert "OK    Backend completed: make secrets-check-ci" in result.stdout
    assert "exit_code: 0" in result.stdout
    assert "output: hidden; use --full to show backend output" in result.stdout
    assert "backend stdout sentinel" not in result.stdout
    assert "backend stderr sentinel" not in result.stderr
    assert is_summary_backend_call(calls[0][1])


def test_secrets_check_ci_and_strict_are_incompatible(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = _mock_backend(monkeypatch)

    result = _invoke(root, "secrets", "check", "--ci", "--strict")

    assert result.exit_code == 2
    assert "do not combine it with --strict" in result.stderr
    assert calls == []


def test_secrets_check_strict_without_ci_still_delegates_to_secrets_check(
    monkeypatch, tmp_path: Path
) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = _mock_backend(monkeypatch)

    result = _invoke(root, "secrets", "check", "--strict")

    assert result.exit_code == 0
    assert calls[0][0] == ["make", "secrets-check"]
    assert calls[0][1]["env"]["STRICT"] == "1"


def test_secrets_check_full_without_ci_still_delegates_to_secrets_check(
    monkeypatch, tmp_path: Path
) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = _mock_backend(monkeypatch)

    result = _invoke(root, "secrets", "check", "--full")

    assert result.exit_code == 0
    assert calls[0][0] == ["make", "secrets-check"]
    assert is_full_backend_call(calls[0][1])


@pytest.mark.parametrize(
    "command",
    [
        ("secrets", "check", "--ci"),
        ("secrets", "check", "--ci", "--full"),
    ],
)
def test_secrets_check_ci_only_invokes_read_only_backend(
    monkeypatch, tmp_path: Path, command: tuple[str, ...]
) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = _mock_backend(monkeypatch)

    result = _invoke(root, *command)

    assert result.exit_code == 0
    assert len(calls) == 1
    argv = calls[0][0]
    assert argv == ["make", "secrets-check-ci"]
    assert not FORBIDDEN_BACKEND_TARGETS.intersection(argv)
    assert argv[0] != "chezmoi"
    assert "sops" not in argv
