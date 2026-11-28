from pathlib import Path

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
    return runner.invoke(app, ["dotfiles", "test", *args], env={"DEVXKIT_DOTFILES_ROOT": str(root)})


def _mock_backend(monkeypatch, returncode: int = 0) -> list[tuple[list[str], dict]]:
    return patch_make_backend(monkeypatch, returncode=returncode)


def test_test_help_shows_fast_only() -> None:
    result = runner.invoke(app, ["dotfiles", "test", "--help"])

    assert result.exit_code == 0
    assert "fast" in result.stdout
    for forbidden in ("all", "system", "docs", "fix"):
        assert forbidden not in result.stdout


def test_dotfiles_help_shows_test_group() -> None:
    result = runner.invoke(app, ["dotfiles", "--help"])

    assert result.exit_code == 0
    assert "test" in result.stdout


def test_fast_delegates_from_dotfiles_root(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = _mock_backend(monkeypatch)

    result = _invoke(root, "fast")

    assert result.exit_code == 0
    assert len(calls) == 1
    argv, kwargs = calls[0]
    assert argv == ["make", "test-fast"]
    assert kwargs["cwd"] == root.resolve()
    assert kwargs["shell"] is False


def test_fast_uses_system_path_outside_devxkit_virtualenv(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    virtualenv = tmp_path / "devxkit-venv"
    monkeypatch.setenv("VIRTUAL_ENV", str(virtualenv))
    monkeypatch.setenv("PATH", f"{virtualenv}/bin:/usr/bin:/bin")
    calls = _mock_backend(monkeypatch)

    result = _invoke(root, "fast")

    assert result.exit_code == 0
    environment = calls[0][1]["env"]
    assert "VIRTUAL_ENV" not in environment
    assert environment["PATH"] == "/usr/bin:/bin"


def test_fast_preserves_backend_failure(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = _mock_backend(monkeypatch, returncode=8)

    result = _invoke(root, "fast")

    assert result.exit_code == 8
    assert calls[0][0] == ["make", "test-fast"]


def test_fast_only_invokes_read_only_target(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = _mock_backend(monkeypatch)

    result = _invoke(root, "fast")

    assert result.exit_code == 0
    assert len(calls) == 1
    assert calls[0][0] == ["make", "test-fast"]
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
