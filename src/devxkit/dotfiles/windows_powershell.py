"""Bounded Windows PowerShell + Oh My Posh materialization from WSL via Chezmoi."""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Annotated

import typer

from ..paths import DotfilesRootError, resolve_dotfiles_root
from .wrappers import BackendExecutionError, sanitized_script_environment

# Exact Chezmoi source paths — single source of truth for check and apply.
WINDOWS_POWERSHELL_SOURCE_PATHS: tuple[str, ...] = (
    "dot_config/powershell/profile-common.ps1",
    "dot_config/oh-my-posh/jesus.omp.json",
    "Documents/WindowsPowerShell/Microsoft.PowerShell_profile.ps1",
    "Documents/PowerShell/Microsoft.PowerShell_profile.ps1",
)

# Destination-relative paths under Windows HOME (post-apply validation).
WINDOWS_POWERSHELL_TARGET_RELATIVE_PATHS: tuple[tuple[str, str], ...] = (
    (".config/powershell/profile-common.ps1", "profile-common.ps1"),
    (".config/oh-my-posh/jesus.omp.json", "jesus.omp.json"),
    (
        "Documents/WindowsPowerShell/Microsoft.PowerShell_profile.ps1",
        "WindowsPowerShell profile",
    ),
    (
        "Documents/PowerShell/Microsoft.PowerShell_profile.ps1",
        "PowerShell profile",
    ),
)

POWERSHELL_USERPROFILE_COMMAND = '[Environment]::GetFolderPath("UserProfile")'

RunCommand = Callable[..., subprocess.CompletedProcess[str]]


class WindowsPowerShellError(RuntimeError):
    """Raised for precondition or orchestration failures (no mutation)."""


def detect_wsl(*, proc_version: str | None = None) -> bool:
    """Return True when running under Windows Subsystem for Linux."""
    if os.environ.get("WSL_DISTRO_NAME") or os.environ.get("WSL_INTEROP"):
        return True
    path = Path("/proc/version")
    try:
        text = proc_version if proc_version is not None else path.read_text(encoding="utf-8")
    except OSError:
        return False
    lowered = text.lower()
    return "microsoft" in lowered or "wsl" in lowered


def require_wsl(*, proc_version: str | None = None) -> None:
    if not detect_wsl(proc_version=proc_version):
        raise WindowsPowerShellError(
            "Windows PowerShell materialization must be run from WSL with Windows interop."
        )


def require_command(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        raise WindowsPowerShellError(
            f"Required command not found: {name}. "
            "Install or fix PATH; this flow does not install tools."
        )
    return path


def ensure_source_files(dotfiles_root: Path) -> None:
    missing = [
        relative
        for relative in WINDOWS_POWERSHELL_SOURCE_PATHS
        if not (dotfiles_root / relative).is_file()
    ]
    if missing:
        joined = ", ".join(missing)
        raise WindowsPowerShellError(
            f"Missing Windows PowerShell source files under {dotfiles_root}: {joined}"
        )


def detect_windows_home(
    *,
    run: RunCommand | None = None,
    environment: dict[str, str] | None = None,
) -> Path:
    """Resolve Windows USERPROFILE via powershell.exe + wslpath (no xargs)."""
    runner = run or subprocess.run
    env = sanitized_script_environment(environment)
    powershell = require_command("powershell.exe")
    wslpath = require_command("wslpath")

    try:
        completed = runner(
            [
                powershell,
                "-NoProfile",
                "-Command",
                POWERSHELL_USERPROFILE_COMMAND,
            ],
            check=False,
            capture_output=True,
            text=True,
            shell=False,
            env=env,
        )
    except OSError as error:
        raise WindowsPowerShellError(f"powershell.exe could not be executed: {error}") from error

    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        raise WindowsPowerShellError(
            "powershell.exe failed to resolve Windows UserProfile"
            + (f": {detail}" if detail else ".")
        )

    win_path = completed.stdout.replace("\r", "").replace("\n", "").strip()
    if not win_path:
        raise WindowsPowerShellError("powershell.exe returned an empty Windows UserProfile path.")

    try:
        converted = runner(
            [wslpath, win_path],
            check=False,
            capture_output=True,
            text=True,
            shell=False,
            env=env,
        )
    except OSError as error:
        raise WindowsPowerShellError(f"wslpath could not be executed: {error}") from error

    if converted.returncode != 0:
        detail = (converted.stderr or converted.stdout or "").strip()
        raise WindowsPowerShellError(
            f"wslpath failed to convert {win_path!r}" + (f": {detail}" if detail else ".")
        )

    linux_path = converted.stdout.replace("\r", "").replace("\n", "").strip()
    if not linux_path:
        raise WindowsPowerShellError("wslpath returned an empty path.")
    return Path(linux_path)


def build_chezmoi_diff_argv(dotfiles_root: Path, windows_home: Path) -> list[str]:
    return [
        "chezmoi",
        f"--source={dotfiles_root}",
        f"--destination={windows_home}",
        "diff",
        "--source-path",
        *WINDOWS_POWERSHELL_SOURCE_PATHS,
    ]


def build_chezmoi_apply_argv(dotfiles_root: Path, windows_home: Path) -> list[str]:
    return [
        "chezmoi",
        f"--source={dotfiles_root}",
        f"--destination={windows_home}",
        "apply",
        "--parent-dirs",
        "--source-path",
        *WINDOWS_POWERSHELL_SOURCE_PATHS,
    ]


def _run_chezmoi(
    argv: Sequence[str],
    *,
    run: RunCommand | None = None,
    environment: dict[str, str] | None = None,
) -> int:
    """Run Chezmoi with inherited stdio so diff/apply evidence stays visible."""
    runner = run or subprocess.run
    env = sanitized_script_environment(environment)
    try:
        completed = runner(
            list(argv),
            check=False,
            text=True,
            shell=False,
            env=env,
        )
    except OSError as error:
        raise BackendExecutionError(f"chezmoi could not be executed: {error}") from error
    return completed.returncode


def validate_applied_targets(windows_home: Path) -> list[str]:
    """Return human OK lines for existing targets; raise if any are missing."""
    lines: list[str] = []
    missing: list[str] = []
    for relative, label in WINDOWS_POWERSHELL_TARGET_RELATIVE_PATHS:
        path = windows_home / relative
        if path.is_file():
            lines.append(f"OK {label}")
        else:
            missing.append(str(path))
    if missing:
        raise WindowsPowerShellError(
            "Post-apply validation failed; missing targets:\n  " + "\n  ".join(missing)
        )
    return lines


def prepare_context(
    *,
    run: RunCommand | None = None,
    environment: dict[str, str] | None = None,
    proc_version: str | None = None,
    dotfiles_root: Path | None = None,
) -> tuple[Path, Path]:
    """Validate preconditions and return (dotfiles_root, windows_home)."""
    require_wsl(proc_version=proc_version)
    require_command("chezmoi")
    root = dotfiles_root if dotfiles_root is not None else resolve_dotfiles_root()
    ensure_source_files(root)
    windows_home = detect_windows_home(run=run, environment=environment)
    return root, windows_home


def run_windows_powershell_check(
    *,
    run: RunCommand | None = None,
    environment: dict[str, str] | None = None,
    proc_version: str | None = None,
    dotfiles_root: Path | None = None,
    echo: Callable[[str], None] | None = None,
) -> int:
    """Read-only Chezmoi diff for the four Windows PowerShell sources."""
    write = echo or (lambda message: typer.echo(message))
    root, windows_home = prepare_context(
        run=run,
        environment=environment,
        proc_version=proc_version,
        dotfiles_root=dotfiles_root,
    )
    write(f"INFO  Windows home: {windows_home}")
    write(f"INFO  Dotfiles source: {root}")
    write("INFO  Scope: 4 Windows PowerShell/Oh My Posh files")
    write("STEP  chezmoi diff")
    argv = build_chezmoi_diff_argv(root, windows_home)
    return _run_chezmoi(argv, run=run, environment=environment)


def run_windows_powershell_apply(
    *,
    run: RunCommand | None = None,
    environment: dict[str, str] | None = None,
    proc_version: str | None = None,
    dotfiles_root: Path | None = None,
    echo: Callable[[str], None] | None = None,
) -> int:
    """Preview via diff, then bounded Chezmoi apply with --parent-dirs."""
    write = echo or (lambda message: typer.echo(message))
    root, windows_home = prepare_context(
        run=run,
        environment=environment,
        proc_version=proc_version,
        dotfiles_root=dotfiles_root,
    )
    write(f"INFO  Windows home: {windows_home}")
    write(f"INFO  Dotfiles source: {root}")
    write("INFO  Scope: 4 Windows PowerShell/Oh My Posh files")
    write("STEP  preview")
    diff_code = _run_chezmoi(
        build_chezmoi_diff_argv(root, windows_home),
        run=run,
        environment=environment,
    )
    if diff_code != 0:
        return diff_code
    write("STEP  apply")
    apply_code = _run_chezmoi(
        build_chezmoi_apply_argv(root, windows_home),
        run=run,
        environment=environment,
    )
    if apply_code != 0:
        return apply_code
    for line in validate_applied_targets(windows_home):
        write(line)
    return 0


def windows_powershell(
    check: Annotated[
        bool,
        typer.Option("--check", help="Read-only Chezmoi diff for the four scoped sources."),
    ] = False,
    apply_files: Annotated[
        bool,
        typer.Option(
            "--apply",
            help="Materialize the four Windows PowerShell/Oh My Posh files (requires --yes).",
        ),
    ] = False,
    yes: Annotated[
        bool,
        typer.Option(
            "--yes",
            help="Confirm bounded Windows HOME mutation (required with --apply; human-only).",
        ),
    ] = False,
    full: Annotated[
        bool,
        typer.Option("--full", help="Show the complete backend output."),
    ] = False,
) -> None:
    """Scoped Windows PowerShell + Oh My Posh materialization from WSL."""
    if check and apply_files:
        typer.echo("ERROR: --check and --apply are mutually exclusive.", err=True)
        raise typer.Exit(code=2)

    # --full is accepted for flag parity with other mutators; Chezmoi output is
    # always streamed (diff is the human evidence for this flow).
    _ = full

    if check:
        try:
            exit_code = run_windows_powershell_check()
        except DotfilesRootError as error:
            typer.echo(f"ERROR: {error}", err=True)
            raise typer.Exit(code=2) from None
        except WindowsPowerShellError as error:
            typer.echo(f"ERROR: {error}", err=True)
            raise typer.Exit(code=1) from None
        except BackendExecutionError as error:
            typer.echo(f"ERROR: {error}", err=True)
            raise typer.Exit(code=127) from None
        if exit_code:
            raise typer.Exit(code=exit_code)
        return

    if apply_files:
        if not yes:
            typer.echo(
                "Refusing to materialize Windows PowerShell files without --yes.",
                err=True,
            )
            typer.echo(
                "Run: devxkit dotfiles windows-powershell --apply --yes",
                err=True,
            )
            raise typer.Exit(code=2)
        try:
            exit_code = run_windows_powershell_apply()
        except DotfilesRootError as error:
            typer.echo(f"ERROR: {error}", err=True)
            raise typer.Exit(code=2) from None
        except WindowsPowerShellError as error:
            typer.echo(f"ERROR: {error}", err=True)
            raise typer.Exit(code=1) from None
        except BackendExecutionError as error:
            typer.echo(f"ERROR: {error}", err=True)
            raise typer.Exit(code=127) from None
        if exit_code:
            raise typer.Exit(code=exit_code)
        return

    typer.echo(
        "Only `devxkit dotfiles windows-powershell --check` or "
        "`devxkit dotfiles windows-powershell --apply --yes` are valid.\n"
        "Preview drift:  devxkit dotfiles windows-powershell --check\n"
        "Apply (human):  devxkit dotfiles windows-powershell --apply --yes",
        err=True,
    )
    raise typer.Exit(code=2)
