"""Bounded WinGet command construction and captured execution orchestration.

Ownership boundary (issue #199 / parent #155):

- Python owns argv construction for status/discovery and apply/verify shapes.
- Python owns captured (non-live) execution of the status/check path via
  ``winget.exe`` / ``winget`` with ``subprocess`` argument arrays and
  ``shell=False``.
- PowerShell remains the live filtered upgrade edge (ProcessStartInfo streaming).
- Package ownership and update sequencing are unchanged.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer

RunCommand = Callable[..., subprocess.CompletedProcess[str]]

SCHEMA_VERSION = 1

# Canonical log file names preserved for portable run artifacts.
LOG_SOURCE = "windows-winget-source.log"
LOG_LIST_INSTALLED = "windows-winget-list-installed.log"
LOG_UPGRADE_LIST = "windows-winget-list.log"
LOG_UPGRADE_LIST_INCLUDE_UNKNOWN = "windows-winget-list-include-unknown.log"


class WinGetMutationKind(StrEnum):
    """Explicit check/status vs apply mutation classification."""

    CHECK = "check"
    APPLY = "apply"


class WinGetExecError(RuntimeError):
    """Raised for precondition or orchestration failures (no silent mutation)."""


@dataclass(frozen=True, slots=True)
class WinGetNativeCommand:
    """One native WinGet invocation with an explicit mutation class."""

    name: str
    log_name: str
    argv: tuple[str, ...]
    mutation: WinGetMutationKind

    def as_json_object(self) -> dict[str, object]:
        return {
            "name": self.name,
            "log_name": self.log_name,
            "argv": list(self.argv),
            "mutation": self.mutation.value,
        }


@dataclass(frozen=True, slots=True)
class WinGetCapturedResult:
    """Normalized captured-run result compatible with PowerShell LastRun* fields."""

    name: str
    log_name: str
    argv: tuple[str, ...]
    mutation: WinGetMutationKind
    exit_code: int | None
    content: str
    log_path: str
    elapsed_seconds: int

    def as_json_object(self) -> dict[str, object]:
        return {
            "name": self.name,
            "log_name": self.log_name,
            "argv": list(self.argv),
            "mutation": self.mutation.value,
            "exit_code": self.exit_code,
            "content": self.content,
            "log_path": self.log_path,
            "elapsed_seconds": self.elapsed_seconds,
        }


@dataclass(frozen=True, slots=True)
class WinGetStatusReport:
    """Status/check orchestration output for the PowerShell adapter."""

    schema_version: int
    mutation: WinGetMutationKind
    winget_executable: str
    commands: tuple[WinGetCapturedResult, ...]

    def as_json_object(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "mutation": self.mutation.value,
            "winget_executable": self.winget_executable,
            "commands": [command.as_json_object() for command in self.commands],
        }

    def command_by_log_name(self, log_name: str) -> WinGetCapturedResult:
        for command in self.commands:
            if command.log_name == log_name:
                return command
        raise KeyError(log_name)


def build_source_update_command() -> WinGetNativeCommand:
    return WinGetNativeCommand(
        name="WinGet sources",
        log_name=LOG_SOURCE,
        argv=("source", "update"),
        mutation=WinGetMutationKind.CHECK,
    )


def build_list_installed_command() -> WinGetNativeCommand:
    return WinGetNativeCommand(
        name="WinGet installed packages",
        log_name=LOG_LIST_INSTALLED,
        argv=("list", "--accept-source-agreements", "--disable-interactivity"),
        mutation=WinGetMutationKind.CHECK,
    )


def build_upgrade_list_command(*, include_unknown: bool = False) -> WinGetNativeCommand:
    argv: list[str] = ["upgrade", "--accept-source-agreements", "--disable-interactivity"]
    if include_unknown:
        argv.insert(1, "--include-unknown")
        return WinGetNativeCommand(
            name="WinGet packages including unknown versions",
            log_name=LOG_UPGRADE_LIST_INCLUDE_UNKNOWN,
            argv=tuple(argv),
            mutation=WinGetMutationKind.CHECK,
        )
    return WinGetNativeCommand(
        name="WinGet packages to upgrade",
        log_name=LOG_UPGRADE_LIST,
        argv=tuple(argv),
        mutation=WinGetMutationKind.CHECK,
    )


def build_package_upgrade_command(
    package_id: str,
    *,
    include_unknown: bool = False,
) -> WinGetNativeCommand:
    """Construct the per-package upgrade argv (APPLY). Execution stays live in PowerShell."""
    if not package_id.strip():
        raise WinGetExecError("package_id is required for apply argv construction")
    argv: list[str] = [
        "upgrade",
        "--id",
        package_id,
        "--exact",
        "--silent",
        "--accept-package-agreements",
        "--accept-source-agreements",
    ]
    if include_unknown:
        argv.append("--include-unknown")
    return WinGetNativeCommand(
        name=f"WinGet package upgrade [{package_id}]",
        log_name="",
        argv=tuple(argv),
        mutation=WinGetMutationKind.APPLY,
    )


def build_list_verify_command(package_id: str) -> WinGetNativeCommand:
    if not package_id.strip():
        raise WinGetExecError("package_id is required for verify argv construction")
    return WinGetNativeCommand(
        name=f"WinGet package verify [{package_id}]",
        log_name="",
        argv=("list", "--id", package_id, "--exact"),
        mutation=WinGetMutationKind.CHECK,
    )


def status_commands() -> tuple[WinGetNativeCommand, ...]:
    """Canonical status/check sequence matching update-windows.ps1 discovery order."""
    return (
        build_source_update_command(),
        build_list_installed_command(),
        build_upgrade_list_command(include_unknown=False),
        build_upgrade_list_command(include_unknown=True),
    )


def resolve_winget_executable(*, which: Callable[[str], str | None] | None = None) -> str:
    """Prefer winget.exe (WSL→Windows) then bare winget."""
    lookup = which or shutil.which
    for candidate in ("winget.exe", "winget"):
        path = lookup(candidate)
        if path:
            return path
    raise WinGetExecError(
        "Required command not found: winget.exe / winget. "
        "Install App Installer / WinGet on the Windows host."
    )


def known_failure_message(exit_code: int | None, text: str) -> str:
    """Preserve Get-WinGetKnownMessage semantics for retry/presentation callers."""
    lowered = text or ""
    code = "" if exit_code is None else str(exit_code)
    if code == "1618" or _matches_another_installer(lowered):
        return "Another installer/MSI transaction is already running. Rerun later."
    if _matches_cache_issue(lowered):
        return (
            "WinGet cache/source issue. Suggested fix: "
            "winget source reset --force; winget source update"
        )
    if code:
        return f"exit {code}"
    return "unknown result"


def _matches_another_installer(text: str) -> bool:
    return bool(
        re.search(
            r"(?i)(another installation|another installer|msi transaction|"
            r"instalaci(?:o|\u00f3)n.*curso)",
            text,
        )
    )


def _matches_cache_issue(text: str) -> bool:
    return bool(re.search(r"(?i)(0x80071130|Fast Cache data not found)", text))


def run_captured_command(
    command: WinGetNativeCommand,
    *,
    log_dir: Path,
    winget_executable: str,
    run: RunCommand | None = None,
    allow_apply: bool = False,
) -> WinGetCapturedResult:
    """Execute one native WinGet argv array with shell=False; write UTF-8 log."""
    if command.mutation is WinGetMutationKind.APPLY and not allow_apply:
        raise WinGetExecError(f"Refusing APPLY command without allow_apply: {command.name}")
    if not command.argv:
        raise WinGetExecError(f"Refusing empty argv for {command.name}")

    log_dir.mkdir(parents=True, exist_ok=True)
    if not command.log_name:
        raise WinGetExecError(f"log_name is required to capture {command.name}")
    log_path = log_dir / command.log_name
    runner = run or subprocess.run
    argv = [winget_executable, *command.argv]
    started = time.monotonic()
    exit_code: int | None
    content: str
    try:
        completed = runner(
            argv,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            shell=False,
        )
        exit_code = int(completed.returncode)
        parts = [part for part in (completed.stdout, completed.stderr) if part]
        content = "\n".join(parts).replace("\r\n", "\n").replace("\r", "\n")
    except OSError as error:
        exit_code = None
        content = str(error)
    elapsed = int(time.monotonic() - started)
    log_path.write_text(content, encoding="utf-8", newline="\n")
    return WinGetCapturedResult(
        name=command.name,
        log_name=command.log_name,
        argv=command.argv,
        mutation=command.mutation,
        exit_code=exit_code,
        content=content,
        log_path=str(log_path),
        elapsed_seconds=elapsed,
    )


def run_status_orchestration(
    *,
    log_dir: Path,
    winget_executable: str | None = None,
    run: RunCommand | None = None,
    which: Callable[[str], str | None] | None = None,
    commands: Sequence[WinGetNativeCommand] | None = None,
) -> WinGetStatusReport:
    """Run the bounded CHECK sequence; never executes APPLY package upgrades."""
    selected = tuple(commands) if commands is not None else status_commands()
    for command in selected:
        if command.mutation is not WinGetMutationKind.CHECK:
            raise WinGetExecError(f"status orchestration refuses non-CHECK command: {command.name}")
    executable = winget_executable or resolve_winget_executable(which=which)
    results = tuple(
        run_captured_command(
            command,
            log_dir=log_dir,
            winget_executable=executable,
            run=run,
            allow_apply=False,
        )
        for command in selected
    )
    return WinGetStatusReport(
        schema_version=SCHEMA_VERSION,
        mutation=WinGetMutationKind.CHECK,
        winget_executable=executable,
        commands=results,
    )


def winget_exec(
    check: Annotated[
        bool,
        typer.Option(
            "--check",
            help="Run the bounded WinGet status/discovery path (no package upgrades).",
        ),
    ] = False,
    log_dir: Annotated[
        Path | None,
        typer.Option(
            "--log-dir",
            help="Directory for canonical windows-winget-*.log artifacts.",
        ),
    ] = None,
    print_argv: Annotated[
        bool,
        typer.Option(
            "--print-argv",
            help="Emit constructed argv JSON for a named kind without executing WinGet.",
        ),
    ] = False,
    kind: Annotated[
        str | None,
        typer.Option(
            "--kind",
            help=(
                "Argv kind for --print-argv: source-update, list-installed, "
                "upgrade-list, upgrade-list-include-unknown, package-upgrade, list-verify."
            ),
        ),
    ] = None,
    package_id: Annotated[
        str | None,
        typer.Option("--package-id", help="Package id for package-upgrade / list-verify."),
    ] = None,
    include_unknown: Annotated[
        bool,
        typer.Option("--include-unknown", help="Include --include-unknown on apply argv."),
    ] = False,
) -> None:
    """Bounded WinGet status execution and argv construction boundary."""
    if check and print_argv:
        typer.echo("ERROR: --check and --print-argv are mutually exclusive.", err=True)
        raise typer.Exit(code=2)

    if print_argv:
        try:
            command = _command_for_kind(
                kind,
                package_id=package_id,
                include_unknown=include_unknown,
            )
        except WinGetExecError as error:
            typer.echo(f"ERROR: {error}", err=True)
            raise typer.Exit(code=2) from None
        typer.echo(json.dumps(command.as_json_object(), ensure_ascii=False))
        return

    if check:
        if log_dir is None:
            typer.echo("ERROR: --check requires --log-dir.", err=True)
            raise typer.Exit(code=2)
        try:
            report = run_status_orchestration(log_dir=log_dir)
        except WinGetExecError as error:
            typer.echo(f"ERROR: {error}", err=True)
            raise typer.Exit(code=1) from None
        typer.echo(json.dumps(report.as_json_object(), ensure_ascii=False))
        return

    typer.echo(
        "Only `devxkit dotfiles winget-exec --check --log-dir <path>` or "
        "`devxkit dotfiles winget-exec --print-argv --kind <kind>` are valid.\n"
        "Status (no package upgrades):  "
        "devxkit dotfiles winget-exec --check --log-dir <path>\n"
        "Argv only (no execution):      "
        "devxkit dotfiles winget-exec --print-argv --kind package-upgrade "
        "--package-id <id>",
        err=True,
    )
    raise typer.Exit(code=2)


def _command_for_kind(
    kind: str | None,
    *,
    package_id: str | None,
    include_unknown: bool,
) -> WinGetNativeCommand:
    if not kind:
        raise WinGetExecError("--print-argv requires --kind")
    normalized = kind.strip().lower()
    if normalized == "source-update":
        return build_source_update_command()
    if normalized == "list-installed":
        return build_list_installed_command()
    if normalized == "upgrade-list":
        return build_upgrade_list_command(include_unknown=False)
    if normalized == "upgrade-list-include-unknown":
        return build_upgrade_list_command(include_unknown=True)
    if normalized == "package-upgrade":
        if not package_id:
            raise WinGetExecError("--kind package-upgrade requires --package-id")
        return build_package_upgrade_command(package_id, include_unknown=include_unknown)
    if normalized == "list-verify":
        if not package_id:
            raise WinGetExecError("--kind list-verify requires --package-id")
        return build_list_verify_command(package_id)
    raise WinGetExecError(f"unknown --kind: {kind}")
