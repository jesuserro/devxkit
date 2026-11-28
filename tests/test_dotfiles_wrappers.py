from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.main import app
from tests.backend_mock import patch_make_backend

runner = CliRunner()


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


def test_secrets_help_shows_check() -> None:
    result = runner.invoke(app, ["dotfiles", "secrets", "--help"])

    assert result.exit_code == 0
    assert "check" in result.stdout


def test_dotfiles_help_shows_read_only_wrapper_groups() -> None:
    result = runner.invoke(app, ["dotfiles", "--help"])

    assert result.exit_code == 0
    assert "secrets" in result.stdout
    assert "mise" in result.stdout


def test_mise_help_shows_check() -> None:
    result = runner.invoke(app, ["dotfiles", "mise", "--help"])

    assert result.exit_code == 0
    assert "check" in result.stdout


def test_secrets_check_delegates_from_dotfiles_root(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    monkeypatch.setenv("STRICT", "inherited-must-not-leak")
    monkeypatch.setenv("MCP_SECRETS_STRICT", "inherited-must-not-leak")
    calls = patch_make_backend(monkeypatch)

    result = _invoke(root, "secrets", "check")

    assert result.exit_code == 0
    assert len(calls) == 1
    argv, kwargs = calls[0]
    assert argv == ["make", "secrets-check"]
    assert kwargs["cwd"] == root.resolve()
    assert kwargs["shell"] is False
    assert "STRICT" not in kwargs["env"]
    assert "MCP_SECRETS_STRICT" not in kwargs["env"]


def test_secrets_check_strict_sets_subprocess_environment(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = patch_make_backend(monkeypatch)

    result = _invoke(root, "secrets", "check", "--strict")

    assert result.exit_code == 0
    assert len(calls) == 1
    argv, kwargs = calls[0]
    assert argv == ["make", "secrets-check"]
    assert kwargs["env"]["STRICT"] == "1"
    assert "MCP_SECRETS_STRICT" not in kwargs["env"]


def test_mise_check_delegates_from_dotfiles_root(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = patch_make_backend(monkeypatch)

    result = _invoke(root, "mise", "check")

    assert result.exit_code == 0
    assert len(calls) == 1
    argv, kwargs = calls[0]
    assert argv == ["make", "mise-check"]
    assert kwargs["cwd"] == root.resolve()
    assert kwargs["shell"] is False


@pytest.mark.parametrize(
    ("command", "target", "returncode"),
    [
        (("secrets", "check"), "secrets-check", 7),
        (("mise", "check"), "mise-check", 9),
    ],
)
def test_backend_failure_exit_code_is_preserved(
    monkeypatch, tmp_path: Path, command: tuple[str, ...], target: str, returncode: int
) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = patch_make_backend(monkeypatch, returncode=returncode)

    result = _invoke(root, *command)

    assert result.exit_code == returncode
    assert calls[0][0] == ["make", target]


@pytest.mark.parametrize(
    "command",
    [
        ("secrets", "check"),
        ("secrets", "check", "--strict"),
        ("mise", "check"),
    ],
)
def test_wrappers_only_invoke_read_only_make_targets(
    monkeypatch, tmp_path: Path, command: tuple[str, ...]
) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = patch_make_backend(monkeypatch)

    result = _invoke(root, *command)

    assert result.exit_code == 0
    assert len(calls) == 1
    argv = calls[0][0]
    assert argv in (["make", "secrets-check"], ["make", "mise-check"])
    forbidden = {"install", "update", "mise-install", "apply", "init"}
    assert not forbidden.intersection(argv)
    assert argv[0] != "chezmoi"
