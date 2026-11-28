from pathlib import Path

from typer.testing import CliRunner

from devxkit.main import app
from tests.backend_mock import patch_make_backend
from tests.cli_assertions import assert_command_options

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
    return runner.invoke(
        app, ["dotfiles", "install", *args], env={"DEVXKIT_DOTFILES_ROOT": str(root)}
    )


def _mock_backend(monkeypatch, returncode: int = 0) -> list[tuple[list[str], dict]]:
    return patch_make_backend(monkeypatch, returncode=returncode)


def test_install_help_shows_check_only() -> None:
    result = runner.invoke(app, ["dotfiles", "install", "--help"])

    assert result.exit_code == 0
    assert_command_options(
        app,
        ("dotfiles", "install"),
        includes=("--check",),
        excludes=("--apply", "--run", "--fix", "--force", "--write", "--yes"),
    )


def test_dotfiles_help_shows_install_command() -> None:
    result = runner.invoke(app, ["dotfiles", "--help"])

    assert result.exit_code == 0
    assert "install" in result.stdout


def test_install_check_delegates_from_dotfiles_root(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = _mock_backend(monkeypatch)

    result = _invoke(root, "--check")

    assert result.exit_code == 0
    assert len(calls) == 1
    argv, kwargs = calls[0]
    assert argv == ["make", "install-check"]
    assert kwargs["cwd"] == root.resolve()
    assert kwargs["shell"] is False


def test_install_check_preserves_backend_failure(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = _mock_backend(monkeypatch, returncode=8)

    result = _invoke(root, "--check")

    assert result.exit_code == 8
    assert calls[0][0] == ["make", "install-check"]


def test_install_without_check_never_invokes_backend(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)

    def unexpected_run(*_args, **_kwargs):
        raise AssertionError("install without --check must not invoke a backend")

    monkeypatch.setattr("devxkit.dotfiles.wrappers.subprocess.run", unexpected_run)

    result = _invoke(root)

    assert result.exit_code != 0
    assert "Only `devxkit dotfiles install --check` is implemented for now." in result.stderr


def test_install_wrapper_only_invokes_read_only_target(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = _mock_backend(monkeypatch)

    result = _invoke(root, "--check")

    assert result.exit_code == 0
    assert len(calls) == 1
    assert calls[0][0] == ["make", "install-check"]
    forbidden_commands = {
        ("make", "install"),
        ("make", "update"),
        ("make", "mise-install"),
        ("chezmoi", "apply"),
        ("chezmoi", "init"),
        ("chezmoi", "update"),
        ("devxkit", "dotfiles", "secrets", "apply"),
    }
    assert tuple(calls[0][0]) not in forbidden_commands
    assert "bin/dotfiles-update" not in calls[0][0]
