import os
import stat
import subprocess
import sys
from pathlib import Path

from devxkit.paths import resolve_dotfiles_root
from devxkit.shell import run_command


def _write_profile_script(root: Path, name: str, body: str) -> Path:
    script = root / "scripts" / name
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


def _run_cli(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["DEVXKIT_DOTFILES_ROOT"] = str(root)
    return subprocess.run(
        [sys.executable, "-m", "devxkit.main", *args],
        check=False,
        capture_output=True,
        env=env,
        text=True,
    )


def test_dotfiles_root_can_be_supplied_by_environment(tmp_path: Path) -> None:
    _write_profile_script(tmp_path, "profile-current.sh", "exit 0")

    root = resolve_dotfiles_root({"DEVXKIT_DOTFILES_ROOT": str(tmp_path)})

    assert root == tmp_path.resolve()


def test_dotfiles_root_supports_legacy_alias(tmp_path: Path) -> None:
    _write_profile_script(tmp_path, "profile-current.sh", "exit 0")

    root = resolve_dotfiles_root({"DOTFILES_ROOT": str(tmp_path)})

    assert root == tmp_path.resolve()


def test_profile_current_delegates_to_shell_script(tmp_path: Path) -> None:
    _write_profile_script(tmp_path, "profile-current.sh", 'printf "delegated-current\\n"')

    result = _run_cli(tmp_path, "profile", "current")

    assert result.returncode == 0
    assert result.stdout == "delegated-current\n"


def test_profile_doctor_delegates_to_shell_script(tmp_path: Path) -> None:
    _write_profile_script(tmp_path, "profile-doctor.sh", 'printf "delegated-doctor\\n"')

    result = _run_cli(tmp_path, "profile", "doctor")

    assert result.returncode == 0
    assert result.stdout == "delegated-doctor\n"


def test_profile_command_preserves_delegated_exit_code(tmp_path: Path) -> None:
    _write_profile_script(tmp_path, "profile-current.sh", "exit 7")

    result = _run_cli(tmp_path, "profile", "current")

    assert result.returncode == 7


def test_profile_command_fails_clearly_when_root_is_invalid(tmp_path: Path) -> None:
    result = _run_cli(tmp_path / "missing", "profile", "current")

    assert result.returncode == 2
    assert "ERROR:" in result.stderr
    assert "WorkstationKit root not found" in result.stderr
    assert "WORKSTATIONKIT_ROOT" in result.stderr


def test_command_execution_explicitly_disables_shell(monkeypatch, tmp_path: Path) -> None:
    observed: dict[str, object] = {}

    def fake_run(argv, **kwargs):
        observed["argv"] = argv
        observed.update(kwargs)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr("devxkit.shell.subprocess.run", fake_run)

    assert run_command(["example", "--flag"], cwd=tmp_path) == 0
    assert observed["argv"] == ["example", "--flag"]
    assert observed["cwd"] == tmp_path
    assert observed["shell"] is False
