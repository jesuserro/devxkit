"""Tests for scoped Windows PowerShell Chezmoi operations."""

from __future__ import annotations

import subprocess
from pathlib import Path

from typer.testing import CliRunner

from devxkit.dotfiles.windows_powershell import (
    WINDOWS_POWERSHELL_SOURCE_PATHS,
    build_chezmoi_apply_argv,
    build_chezmoi_diff_argv,
    detect_windows_home,
    run_windows_powershell_apply,
    run_windows_powershell_check,
)
from devxkit.main import app
from tests.cli_assertions import assert_command_options

runner = CliRunner()


def _valid_dotfiles_root(tmp_path: Path) -> Path:
    root = tmp_path / "dotfiles"
    for relative in WINDOWS_POWERSHELL_SOURCE_PATHS:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if relative.endswith(".json"):
            path.write_text('{"version": 4, "blocks": []}\n', encoding="utf-8")
        else:
            path.write_text("# fixture\n", encoding="utf-8")
    (root / "scripts").mkdir(parents=True, exist_ok=True)
    profile = root / "scripts" / "profile-current.sh"
    profile.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    profile.chmod(0o700)
    return root


def _invoke(root: Path, *args: str):
    return runner.invoke(
        app,
        ["dotfiles", "windows-powershell", *args],
        env={"DEVXKIT_DOTFILES_ROOT": str(root)},
    )


def test_help_exposes_relevant_options_only() -> None:
    result = runner.invoke(app, ["dotfiles", "windows-powershell", "--help"])

    assert result.exit_code == 0
    assert_command_options(
        app,
        ("dotfiles", "windows-powershell"),
        includes=("--check", "--apply", "--yes", "--full"),
        excludes=("--force", "--install", "--dry-run", "--json"),
    )


def test_no_flags_exits_2_without_subprocess(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls: list[list[str]] = []

    def boom(*_args, **_kwargs):
        raise AssertionError("no subprocess expected")

    monkeypatch.setattr("devxkit.dotfiles.windows_powershell.subprocess.run", boom)
    monkeypatch.setattr(
        "devxkit.dotfiles.windows_powershell.shutil.which",
        lambda _name: (_ for _ in ()).throw(AssertionError("no which")),
    )

    result = _invoke(root)

    assert result.exit_code == 2
    assert "windows-powershell --check" in result.stderr
    assert "windows-powershell --apply --yes" in result.stderr
    assert calls == []


def test_check_and_apply_mutually_exclusive(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)

    def boom(*_args, **_kwargs):
        raise AssertionError("no subprocess expected")

    monkeypatch.setattr("devxkit.dotfiles.windows_powershell.subprocess.run", boom)

    result = _invoke(root, "--check", "--apply")

    assert result.exit_code == 2
    assert "mutually exclusive" in result.stderr


def test_apply_without_yes_refuses(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)

    def boom(*_args, **_kwargs):
        raise AssertionError("no mutation expected")

    monkeypatch.setattr("devxkit.dotfiles.windows_powershell.subprocess.run", boom)

    result = _invoke(root, "--apply")

    assert result.exit_code == 2
    assert "without --yes" in result.stderr


def test_outside_wsl_fails_without_chezmoi(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls: list[list[str]] = []

    def fake_run(argv, **_kwargs):
        calls.append(list(argv))
        raise AssertionError("chezmoi must not run outside WSL")

    monkeypatch.setenv("WSL_DISTRO_NAME", "")
    monkeypatch.delenv("WSL_INTEROP", raising=False)
    monkeypatch.setattr(
        "devxkit.dotfiles.windows_powershell.detect_wsl",
        lambda **_kwargs: False,
    )
    monkeypatch.setattr("devxkit.dotfiles.windows_powershell.subprocess.run", fake_run)

    result = _invoke(root, "--check")

    assert result.exit_code == 1
    assert "must be run from WSL" in result.stderr
    assert calls == []


def test_missing_powershell_fails_safely(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)

    def fake_which(name: str) -> str | None:
        if name == "powershell.exe":
            return None
        return f"/usr/bin/{name}"

    monkeypatch.setattr(
        "devxkit.dotfiles.windows_powershell.detect_wsl",
        lambda **_kwargs: True,
    )
    monkeypatch.setattr("devxkit.dotfiles.windows_powershell.shutil.which", fake_which)

    result = _invoke(root, "--check")

    assert result.exit_code == 1
    assert "powershell.exe" in result.stderr


def test_missing_wslpath_fails_safely(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)

    def fake_which(name: str) -> str | None:
        if name == "wslpath":
            return None
        return f"/usr/bin/{name}"

    monkeypatch.setattr(
        "devxkit.dotfiles.windows_powershell.detect_wsl",
        lambda **_kwargs: True,
    )
    monkeypatch.setattr("devxkit.dotfiles.windows_powershell.shutil.which", fake_which)

    # powershell succeeds in which; detect_windows_home fails on wslpath
    def fake_run(argv, **_kwargs):
        if "powershell.exe" in argv[0] or argv[0].endswith("powershell.exe"):
            return subprocess.CompletedProcess(argv, 0, stdout="C:\\Users\\Example\r\n", stderr="")
        raise AssertionError(f"unexpected: {argv}")

    monkeypatch.setattr("devxkit.dotfiles.windows_powershell.subprocess.run", fake_run)

    result = _invoke(root, "--check")

    assert result.exit_code == 1
    assert "wslpath" in result.stderr


def test_missing_chezmoi_fails_safely(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)

    def fake_which(name: str) -> str | None:
        if name == "chezmoi":
            return None
        return f"/usr/bin/{name}"

    monkeypatch.setattr(
        "devxkit.dotfiles.windows_powershell.detect_wsl",
        lambda **_kwargs: True,
    )
    monkeypatch.setattr("devxkit.dotfiles.windows_powershell.shutil.which", fake_which)

    result = _invoke(root, "--check")

    assert result.exit_code == 1
    assert "chezmoi" in result.stderr


def test_detect_windows_home_normalizes_crlf(monkeypatch) -> None:
    def fake_which(name: str) -> str:
        return f"/mock/{name}"

    def fake_run(argv, **_kwargs):
        if argv[0].endswith("powershell.exe") or argv[0] == "/mock/powershell.exe":
            return subprocess.CompletedProcess(argv, 0, stdout="C:\\Users\\Example\r\n", stderr="")
        if argv[0].endswith("wslpath") or argv[0] == "/mock/wslpath":
            assert argv[1] == r"C:\Users\Example"
            return subprocess.CompletedProcess(argv, 0, stdout="/mnt/c/Users/Example\n", stderr="")
        raise AssertionError(argv)

    monkeypatch.setattr("devxkit.dotfiles.windows_powershell.shutil.which", fake_which)
    home = detect_windows_home(run=fake_run)
    assert home == Path("/mnt/c/Users/Example")
    assert "\r" not in str(home)
    assert "\n" not in str(home)


def test_diff_argv_exact_scope(tmp_path: Path) -> None:
    root = tmp_path / "dotfiles"
    dest = Path("/mnt/c/Users/Example")
    argv = build_chezmoi_diff_argv(root, dest)

    assert argv[0] == "chezmoi"
    assert f"--source={root}" in argv
    assert f"--destination={dest}" in argv
    assert "diff" in argv
    assert "--source-path" in argv
    assert "--force" not in argv
    assert argv[argv.index("--source-path") + 1 :] == list(WINDOWS_POWERSHELL_SOURCE_PATHS)
    assert len(WINDOWS_POWERSHELL_SOURCE_PATHS) == 4


def test_apply_argv_exact_scope(tmp_path: Path) -> None:
    root = tmp_path / "dotfiles"
    dest = Path("/mnt/c/Users/Example")
    argv = build_chezmoi_apply_argv(root, dest)

    assert argv[0] == "chezmoi"
    assert f"--source={root}" in argv
    assert f"--destination={dest}" in argv
    assert "apply" in argv
    assert "--parent-dirs" in argv
    assert "--source-path" in argv
    assert "--force" not in argv
    assert "." not in argv
    assert "$HOME" not in argv
    assert not any("Documents/**" in part for part in argv)
    assert argv[argv.index("--source-path") + 1 :] == list(WINDOWS_POWERSHELL_SOURCE_PATHS)


def test_check_uses_explicit_source_not_global_chezmoi(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    windows_home = tmp_path / "winhome"
    windows_home.mkdir()
    messages: list[str] = []
    calls: list[list[str]] = []

    def fake_which(name: str) -> str:
        return f"/mock/{name}"

    def fake_run(argv, **kwargs):
        argv_list = list(argv)
        calls.append(argv_list)
        env = kwargs.get("env") or {}
        assert "VIRTUAL_ENV" not in env
        assert "PYTHONPATH" not in env
        if "powershell.exe" in argv_list[0]:
            return subprocess.CompletedProcess(
                argv_list, 0, stdout="C:\\Users\\Example\n", stderr=""
            )
        if "wslpath" in argv_list[0]:
            return subprocess.CompletedProcess(argv_list, 0, stdout=f"{windows_home}\n", stderr="")
        if argv_list[0] == "chezmoi":
            assert f"--source={root}" in argv_list
            assert f"--destination={windows_home}" in argv_list
            assert "diff" in argv_list
            # Must not invoke global source-path discovery.
            assert "source-path" not in argv_list[1:3]
            return subprocess.CompletedProcess(argv_list, 0, stdout="", stderr="")
        raise AssertionError(argv_list)

    monkeypatch.setattr(
        "devxkit.dotfiles.windows_powershell.detect_wsl",
        lambda **_kwargs: True,
    )
    monkeypatch.setattr("devxkit.dotfiles.windows_powershell.shutil.which", fake_which)

    code = run_windows_powershell_check(
        run=fake_run,
        dotfiles_root=root,
        echo=messages.append,
    )

    assert code == 0
    assert any("Windows home:" in line for line in messages)
    chezmoi_calls = [c for c in calls if c and c[0] == "chezmoi"]
    assert len(chezmoi_calls) == 1
    assert chezmoi_calls[0] == build_chezmoi_diff_argv(root, windows_home)


def test_apply_preview_then_apply_and_validates(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    windows_home = tmp_path / "winhome"
    windows_home.mkdir()
    messages: list[str] = []
    calls: list[list[str]] = []

    def fake_which(name: str) -> str:
        return f"/mock/{name}"

    def fake_run(argv, **_kwargs):
        argv_list = list(argv)
        calls.append(argv_list)
        if "powershell.exe" in argv_list[0]:
            return subprocess.CompletedProcess(argv_list, 0, stdout="C:\\Users\\x\n", stderr="")
        if "wslpath" in argv_list[0]:
            return subprocess.CompletedProcess(argv_list, 0, stdout=f"{windows_home}\n", stderr="")
        if argv_list[0] == "chezmoi" and "diff" in argv_list:
            return subprocess.CompletedProcess(argv_list, 0, stdout="diff\n", stderr="")
        if argv_list[0] == "chezmoi" and "apply" in argv_list:
            assert "--parent-dirs" in argv_list
            assert "--force" not in argv_list
            for relative, _label in (
                (".config/powershell/profile-common.ps1", ""),
                (".config/oh-my-posh/jesus.omp.json", ""),
                ("Documents/WindowsPowerShell/Microsoft.PowerShell_profile.ps1", ""),
                ("Documents/PowerShell/Microsoft.PowerShell_profile.ps1", ""),
            ):
                path = windows_home / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("ok\n", encoding="utf-8")
            return subprocess.CompletedProcess(argv_list, 0, stdout="", stderr="")
        raise AssertionError(argv_list)

    monkeypatch.setattr(
        "devxkit.dotfiles.windows_powershell.detect_wsl",
        lambda **_kwargs: True,
    )
    monkeypatch.setattr("devxkit.dotfiles.windows_powershell.shutil.which", fake_which)

    code = run_windows_powershell_apply(
        run=fake_run,
        dotfiles_root=root,
        echo=messages.append,
    )

    assert code == 0
    assert "STEP  preview" in messages
    assert "STEP  apply" in messages
    assert "OK profile-common.ps1" in messages
    assert "OK jesus.omp.json" in messages
    assert "OK WindowsPowerShell profile" in messages
    assert "OK PowerShell profile" in messages
    chezmoi = [c for c in calls if c and c[0] == "chezmoi"]
    assert len(chezmoi) == 2
    assert "diff" in chezmoi[0]
    assert "apply" in chezmoi[1]


def test_yes_alone_does_not_mutate(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)

    def boom(*_args, **_kwargs):
        raise AssertionError("no subprocess")

    monkeypatch.setattr("devxkit.dotfiles.windows_powershell.subprocess.run", boom)
    result = _invoke(root, "--yes")
    assert result.exit_code == 2
