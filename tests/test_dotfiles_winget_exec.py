"""Tests for bounded WinGet command construction and status orchestration."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.dotfiles.winget_exec import (
    LOG_LIST_INSTALLED,
    LOG_SOURCE,
    LOG_UPGRADE_LIST,
    LOG_UPGRADE_LIST_INCLUDE_UNKNOWN,
    WinGetExecError,
    WinGetMutationKind,
    build_list_installed_command,
    build_list_verify_command,
    build_package_upgrade_command,
    build_source_update_command,
    build_upgrade_list_command,
    known_failure_message,
    resolve_winget_executable,
    run_captured_command,
    run_status_orchestration,
    status_commands,
)
from devxkit.main import app

runner = CliRunner()


class FakeCompleted:
    def __init__(self, returncode: int, stdout: str = "", stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def test_status_commands_are_explicit_check_mutations() -> None:
    commands = status_commands()
    assert [command.mutation for command in commands] == [WinGetMutationKind.CHECK] * 4
    assert [command.log_name for command in commands] == [
        LOG_SOURCE,
        LOG_LIST_INSTALLED,
        LOG_UPGRADE_LIST,
        LOG_UPGRADE_LIST_INCLUDE_UNKNOWN,
    ]
    assert build_source_update_command().argv == ("source", "update")
    assert build_list_installed_command().argv == (
        "list",
        "--accept-source-agreements",
        "--disable-interactivity",
    )
    assert build_upgrade_list_command(include_unknown=False).argv == (
        "upgrade",
        "--accept-source-agreements",
        "--disable-interactivity",
    )
    assert build_upgrade_list_command(include_unknown=True).argv == (
        "upgrade",
        "--include-unknown",
        "--accept-source-agreements",
        "--disable-interactivity",
    )


def test_package_upgrade_argv_is_apply_and_matches_powershell_contract() -> None:
    command = build_package_upgrade_command("GitHub.cli", include_unknown=True)

    assert command.mutation is WinGetMutationKind.APPLY
    assert command.argv == (
        "upgrade",
        "--id",
        "GitHub.cli",
        "--exact",
        "--silent",
        "--accept-package-agreements",
        "--accept-source-agreements",
        "--include-unknown",
    )
    assert build_list_verify_command("GitHub.cli").argv == (
        "list",
        "--id",
        "GitHub.cli",
        "--exact",
    )


def test_known_failure_message_preserves_retry_hints() -> None:
    assert "Another installer" in known_failure_message(1618, "")
    assert "winget source reset --force" in known_failure_message(1, "Fast Cache data not found")
    assert known_failure_message(42, "") == "exit 42"
    assert known_failure_message(None, "") == "unknown result"


def test_run_captured_writes_utf8_log_and_refuses_apply_by_default(
    tmp_path: Path,
) -> None:
    calls: list[list[str]] = []

    def fake_run(argv, **_kwargs):
        calls.append(list(argv))
        return FakeCompleted(0, stdout="ok\r\n", stderr="")

    result = run_captured_command(
        build_source_update_command(),
        log_dir=tmp_path,
        winget_executable="/fake/winget.exe",
        run=fake_run,
    )

    assert calls == [["/fake/winget.exe", "source", "update"]]
    assert result.exit_code == 0
    assert result.content == "ok\n"
    assert (tmp_path / LOG_SOURCE).read_text(encoding="utf-8") == "ok\n"

    with pytest.raises(WinGetExecError, match="Refusing APPLY"):
        run_captured_command(
            build_package_upgrade_command("GitHub.cli"),
            log_dir=tmp_path,
            winget_executable="/fake/winget.exe",
            run=fake_run,
            allow_apply=False,
        )


def test_status_orchestration_runs_check_sequence_only(tmp_path: Path) -> None:
    recorded: list[list[str]] = []

    def fake_run(argv, **_kwargs):
        recorded.append(list(argv))
        return FakeCompleted(0, stdout=f"out-{len(recorded)}")

    report = run_status_orchestration(
        log_dir=tmp_path,
        winget_executable="/fake/winget.exe",
        run=fake_run,
    )

    assert report.mutation is WinGetMutationKind.CHECK
    assert report.schema_version == 1
    assert len(report.commands) == 4
    assert [command[1:] for command in recorded] == [list(item.argv) for item in status_commands()]
    installed = report.command_by_log_name(LOG_LIST_INSTALLED)
    assert installed.content == "out-2"
    assert (tmp_path / LOG_UPGRADE_LIST).exists()


def test_status_orchestration_rejects_apply_in_command_list(tmp_path: Path) -> None:
    with pytest.raises(WinGetExecError, match="refuses non-CHECK"):
        run_status_orchestration(
            log_dir=tmp_path,
            winget_executable="/fake/winget.exe",
            commands=(build_package_upgrade_command("GitHub.cli"),),
            run=lambda *_a, **_k: FakeCompleted(0),
        )


def test_resolve_winget_prefers_exe() -> None:
    assert (
        resolve_winget_executable(
            which=lambda name: "/mnt/c/winget.exe" if name == "winget.exe" else None
        )
        == "/mnt/c/winget.exe"
    )
    with pytest.raises(WinGetExecError, match="winget"):
        resolve_winget_executable(which=lambda _name: None)


def test_winget_exec_check_emits_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(_argv, **_kwargs):
        return FakeCompleted(0, stdout="table")

    monkeypatch.setattr("devxkit.dotfiles.winget_exec.subprocess.run", fake_run)
    monkeypatch.setattr(
        "devxkit.dotfiles.winget_exec.resolve_winget_executable",
        lambda **_kwargs: "/fake/winget.exe",
    )

    result = runner.invoke(
        app,
        ["dotfiles", "winget-exec", "--check", "--log-dir", str(tmp_path)],
    )

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["mutation"] == "check"
    assert payload["schema_version"] == 1
    assert len(payload["commands"]) == 4
    assert payload["commands"][0]["argv"] == ["source", "update"]


def test_winget_exec_print_argv_does_not_execute(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "devxkit.dotfiles.winget_exec.subprocess.run",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("no execution")),
    )

    result = runner.invoke(
        app,
        [
            "dotfiles",
            "winget-exec",
            "--print-argv",
            "--kind",
            "package-upgrade",
            "--package-id",
            "GitHub.cli",
        ],
    )

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["mutation"] == "apply"
    assert payload["argv"][0] == "upgrade"


def test_winget_exec_requires_explicit_mode() -> None:
    result = runner.invoke(app, ["dotfiles", "winget-exec"])

    assert result.exit_code == 2
    assert "--check" in result.stderr


def test_windows_native_status_smoke_without_package_upgrades(tmp_path: Path) -> None:
    """Live discovery smoke only when explicitly opted in; never package upgrades."""
    import os

    if os.environ.get("DOTFILES_WINGET_STATUS_SMOKE") != "1":
        pytest.skip("set DOTFILES_WINGET_STATUS_SMOKE=1 for live WinGet status smoke")
    if shutil_which_winget() is None:
        pytest.skip("winget.exe / winget not available")

    report = run_status_orchestration(log_dir=tmp_path)
    assert report.mutation is WinGetMutationKind.CHECK
    assert len(report.commands) == 4
    for command in report.commands:
        assert command.mutation is WinGetMutationKind.CHECK
        assert Path(command.log_path).is_file()
        # Status path never targets a package id (that would be APPLY).
        assert "--id" not in command.argv


def test_windows_native_executable_boundary_resolves_without_mutation() -> None:
    """Non-destructive native boundary: resolve winget.exe / winget when present."""
    executable = shutil_which_winget()
    if executable is None:
        pytest.skip("winget.exe / winget not available")
    assert executable.endswith("winget.exe") or executable.endswith("winget")


def shutil_which_winget() -> str | None:
    try:
        return resolve_winget_executable()
    except WinGetExecError:
        return None


def test_run_captured_uses_shell_false(tmp_path: Path) -> None:
    seen: dict[str, object] = {}

    def fake_run(argv, **kwargs):
        seen["argv"] = list(argv)
        seen["shell"] = kwargs.get("shell")
        return FakeCompleted(0, stdout="x")

    run_captured_command(
        build_list_installed_command(),
        log_dir=tmp_path,
        winget_executable="winget.exe",
        run=fake_run,
    )

    assert seen["shell"] is False
    assert isinstance(seen["argv"], list)
