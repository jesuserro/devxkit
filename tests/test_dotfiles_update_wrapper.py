import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.main import app
from tests.backend_mock import patch_make_backend
from tests.cli_assertions import assert_command_options

runner = CliRunner()

FORBIDDEN_MUTATING_TARGETS = {
    "update",
    "install",
    "mise-install",
}


def _valid_dotfiles_root(tmp_path: Path) -> Path:
    root = tmp_path / "dotfiles"
    (root / "scripts").mkdir(parents=True)
    profile_script = root / "scripts" / "profile-current.sh"
    profile_script.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    profile_script.chmod(0o700)
    (root / "Makefile").touch()
    backend = root / "bin" / "dotfiles-update"
    backend.parent.mkdir(parents=True, exist_ok=True)
    backend.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    backend.chmod(0o755)
    return root


def _invoke(root: Path, *args: str, **env: str):
    environment = {"DEVXKIT_DOTFILES_ROOT": str(root), **env}
    return runner.invoke(app, ["dotfiles", "update", *args], env=environment)


def _mock_update_apply_backend(
    monkeypatch,
    *,
    make_returncode: int = 0,
    backend_returncode: int = 0,
) -> tuple[list[tuple[list[str], dict]], list[tuple[list[str], dict]]]:
    make_calls: list[tuple[list[str], dict]] = []
    backend_calls: list[tuple[list[str], dict]] = []

    class MakePopen:
        def __init__(self, argv, **kwargs):
            argv_list = list(argv)
            kwargs_copy = dict(kwargs)
            make_calls.append((argv_list, kwargs_copy))
            self._returncode = make_returncode
            self.args = argv_list
            self.stdout = iter([])

        def wait(self) -> int:
            return self._returncode

    def fake_run(argv, **kwargs):
        argv_list = list(argv)
        kwargs_copy = dict(kwargs)
        if argv_list[:1] == ["make"]:
            make_calls.append((argv_list, kwargs_copy))
            return type("Completed", (), {"returncode": make_returncode})()
        backend_calls.append((argv_list, kwargs_copy))
        return type("Completed", (), {"returncode": backend_returncode})()

    def unexpected_popen(argv, **kwargs):
        argv_list = list(argv)
        if argv_list[:1] != ["make"]:
            raise AssertionError("launcher backend must use subprocess.run, not Popen")
        return MakePopen(argv, **kwargs)

    monkeypatch.setattr("devxkit.dotfiles.wrappers.subprocess.Popen", MakePopen)
    monkeypatch.setattr("devxkit.dotfiles.wrappers.subprocess.run", fake_run)
    monkeypatch.setattr("devxkit.dotfiles.apply_flow.subprocess.Popen", unexpected_popen)
    monkeypatch.setattr("devxkit.dotfiles.apply_flow.subprocess.run", fake_run)
    return make_calls, backend_calls


def test_update_help_shows_check_and_apply() -> None:
    result = runner.invoke(app, ["dotfiles", "update", "--help"])

    assert result.exit_code == 0
    assert_command_options(
        app,
        ("dotfiles", "update"),
        includes=("--check", "--apply", "--yes"),
        excludes=("--run", "--fix", "--install", "--pull", "--force"),
    )


def test_update_check_delegates_from_dotfiles_root(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = patch_make_backend(monkeypatch)

    result = _invoke(root, "--check")

    assert result.exit_code == 0
    assert len(calls) == 1
    argv, kwargs = calls[0]
    assert argv == ["make", "update-check"]
    assert kwargs["cwd"] == root.resolve()
    assert kwargs["shell"] is False


def test_update_check_fails_closed_on_workstationkit_without_legacy_backend(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    root = tmp_path / "workstationkit"
    root.mkdir()
    (root / "flake.nix").touch()

    def unexpected_run(*_args, **_kwargs):
        raise AssertionError("retired update target must not execute on WorkstationKit")

    monkeypatch.setattr("devxkit.dotfiles.wrappers.subprocess.run", unexpected_run)
    result = runner.invoke(
        app,
        ["dotfiles", "update", "--check"],
        env={"WORKSTATIONKIT_ROOT": str(root)},
    )

    assert result.exit_code == 2
    assert "retired Dotfiles backend is unavailable" in result.stderr
    assert "Nix/Home Manager" in result.stderr


def test_update_check_preserves_backend_failure(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    patch_make_backend(monkeypatch, returncode=8)

    result = _invoke(root, "--check")

    assert result.exit_code == 8


def test_update_without_flags_never_invokes_backend(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)

    def unexpected_run(*_args, **_kwargs):
        raise AssertionError("update without --check or --apply must not invoke a backend")

    monkeypatch.setattr("devxkit.dotfiles.wrappers.subprocess.run", unexpected_run)
    monkeypatch.setattr("devxkit.dotfiles.apply_flow.subprocess.run", unexpected_run)

    result = _invoke(root)

    assert result.exit_code == 2
    assert "devxkit dotfiles update --check" in result.stderr
    assert "devxkit dotfiles update --apply --yes" in result.stderr


def test_update_check_and_apply_are_mutually_exclusive(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)

    def unexpected_run(*_args, **_kwargs):
        raise AssertionError("mutually exclusive flags must not invoke backends")

    monkeypatch.setattr("devxkit.dotfiles.wrappers.subprocess.run", unexpected_run)

    result = _invoke(root, "--check", "--apply", "--yes")

    assert result.exit_code == 2
    assert "mutually exclusive" in result.stderr


def test_update_apply_without_yes_refuses_and_does_not_mutate(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)

    def unexpected_run(*_args, **_kwargs):
        raise AssertionError("--apply without --yes must not mutate")

    monkeypatch.setattr("devxkit.dotfiles.wrappers.subprocess.run", unexpected_run)
    monkeypatch.setattr("devxkit.dotfiles.apply_flow.subprocess.run", unexpected_run)

    result = _invoke(root, "--apply")

    assert result.exit_code == 2
    assert "Refusing to run mutative update without --yes." in result.stderr
    assert "devxkit dotfiles update --apply --yes" in result.stderr


def test_update_apply_yes_delegates_to_dotfiles_update_after_preflight(
    monkeypatch, tmp_path: Path
) -> None:
    root = _valid_dotfiles_root(tmp_path)
    make_calls, backend_calls = _mock_update_apply_backend(monkeypatch)

    result = _invoke(root, "--apply", "--yes")

    assert result.exit_code == 0
    assert len(make_calls) == 1
    assert make_calls[0][0] == ["make", "update-check"]
    assert len(backend_calls) == 1
    assert backend_calls[0][0] == [str((root / "bin" / "dotfiles-update").resolve())]
    assert backend_calls[0][1]["cwd"] == root.resolve()
    assert backend_calls[0][1]["env"]["DOTFILES_DIR"] == str(root.resolve())
    assert backend_calls[0][1]["stdout"] is None
    assert backend_calls[0][1]["stderr"] is None
    assert backend_calls[0][1]["stdin"] is None
    assert "launching dotfiles-update" in result.stdout
    assert "interactive launcher" in result.stdout
    assert "OK    dotfiles-update completed" in result.stdout


def test_update_check_uses_captured_backend_summary(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = patch_make_backend(monkeypatch)

    result = _invoke(root, "--check")

    assert result.exit_code == 0
    assert calls[0][1]["stdout"] is subprocess.PIPE
    assert "output: hidden; use --full to show backend output" in result.stdout


def test_update_apply_yes_aborts_when_preflight_fails(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    make_calls, backend_calls = _mock_update_apply_backend(monkeypatch, make_returncode=3)

    result = _invoke(root, "--apply", "--yes")

    assert result.exit_code == 3
    assert len(make_calls) == 1
    assert make_calls[0][0] == ["make", "update-check"]
    assert backend_calls == []


def test_update_apply_yes_sanitizes_subprocess_environment(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    make_calls, backend_calls = _mock_update_apply_backend(monkeypatch)

    result = _invoke(
        root,
        "--apply",
        "--yes",
        VIRTUAL_ENV="/fake/devxkit/venv",
        PYTHONPATH="/fake",
        PATH="/usr/bin:/bin:/usr/local/bin",
    )

    assert result.exit_code == 0
    for _, kwargs in make_calls + backend_calls:
        assert "VIRTUAL_ENV" not in kwargs["env"]
        assert "PYTHONPATH" not in kwargs["env"]
        assert "/usr/bin" in kwargs["env"]["PATH"]
    assert backend_calls[0][1]["env"]["DOTFILES_DIR"] == str(root.resolve())


def test_update_check_sanitizes_subprocess_environment(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = patch_make_backend(monkeypatch)

    result = _invoke(
        root,
        "--check",
        VIRTUAL_ENV="/fake/devxkit/venv",
        PYTHONPATH="/fake",
    )

    assert result.exit_code == 0
    assert "VIRTUAL_ENV" not in calls[0][1]["env"]
    assert "PYTHONPATH" not in calls[0][1]["env"]


@pytest.mark.parametrize("target", sorted(FORBIDDEN_MUTATING_TARGETS))
def test_update_check_never_invokes_forbidden_make_targets(
    monkeypatch, tmp_path: Path, target: str
) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = patch_make_backend(monkeypatch)

    result = _invoke(root, "--check")

    assert result.exit_code == 0
    assert calls[0][0] == ["make", "update-check"]
    assert calls[0][0][1] != target
