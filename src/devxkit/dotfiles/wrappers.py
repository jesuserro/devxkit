"""Safe delegation to canonical read-only dotfiles Make targets."""

import os
import subprocess
import sys
from collections import deque
from pathlib import Path

from ..paths import resolve_dotfiles_root

DEFAULT_TAIL_LINES = 40


class BackendExecutionError(RuntimeError):
    """Raised when the canonical backend cannot be started."""


def sanitized_script_environment(base: dict[str, str] | None = None) -> dict[str, str]:
    """Return a subprocess environment without devxkit/Python venv leakage."""
    environment = os.environ.copy() if base is None else base.copy()
    environment.pop("VIRTUAL_ENV", None)
    environment.pop("PYTHONPATH", None)
    return environment


def _print_summary_success(
    *,
    target: str,
    summary_label: str,
    dry_run: bool,
    has_warnings: bool,
) -> None:
    state = "WARN" if has_warnings else "OK  "
    detail = " with warnings" if has_warnings else ""
    if summary_label == "Preflight":
        print(f"{state}  Preflight completed{detail}: make {target}")
    else:
        mode = " (dry-run; no real installation)" if dry_run else ""
        print(f"{state}  Backend completed{detail}{mode}: make {target}")
    print("      exit_code: 0")
    print("      output: hidden; use --full to show backend output")


def _print_summary_failure(
    *,
    target: str,
    summary_label: str,
    returncode: int,
    tail: deque[str],
    on_failure_note: str | None,
    tail_lines: int,
) -> None:
    print(f"FAIL  {summary_label} failed: make {target}", file=sys.stderr)
    print(f"      exit_code: {returncode}", file=sys.stderr)
    if on_failure_note:
        print(f"      {on_failure_note}", file=sys.stderr)
    print(f"      Last {tail_lines} output lines:", file=sys.stderr)
    for line in tail:
        print(f"      {line}", file=sys.stderr)


def _run_make_target_summary(
    target: str,
    *,
    root: Path,
    environment: dict[str, str],
    dry_run: bool,
    summary_label: str,
    on_failure_note: str | None,
    tail_lines: int = DEFAULT_TAIL_LINES,
) -> int:
    tail: deque[str] = deque(maxlen=tail_lines)
    has_warnings = False

    try:
        process = subprocess.Popen(
            ["make", target],
            cwd=root,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            shell=False,
            bufsize=1,
        )
    except OSError as error:
        raise BackendExecutionError("make could not be executed") from error

    assert process.stdout is not None
    for line in process.stdout:
        if "PASS_WITH_WARNINGS" in line:
            has_warnings = True
        tail.append(line.rstrip("\n"))

    returncode = process.wait()
    if returncode:
        _print_summary_failure(
            target=target,
            summary_label=summary_label,
            returncode=returncode,
            tail=tail,
            on_failure_note=on_failure_note,
            tail_lines=tail_lines,
        )
    else:
        _print_summary_success(
            target=target,
            summary_label=summary_label,
            dry_run=dry_run,
            has_warnings=has_warnings,
        )
    return returncode


def run_make_target(
    target: str,
    *,
    strict: bool | None = None,
    dry_run: bool = False,
    isolate_virtualenv: bool = False,
    full_output: bool = True,
    summary_label: str = "Backend",
    on_failure_note: str | None = None,
) -> int:
    """Run one fixed Make target from the central dotfiles root."""
    root = resolve_dotfiles_root()
    environment = os.environ.copy()
    if isolate_virtualenv:
        virtualenv = environment.pop("VIRTUAL_ENV", None)
        if virtualenv:
            virtualenv_root = Path(virtualenv)
            virtualenv_bins = {
                (virtualenv_root / "bin").resolve(),
                (virtualenv_root / "Scripts").resolve(),
            }
            environment["PATH"] = os.pathsep.join(
                entry
                for entry in environment.get("PATH", "").split(os.pathsep)
                if Path(entry).resolve() not in virtualenv_bins
            )
    environment = sanitized_script_environment(environment)
    if strict is not None:
        environment.pop("STRICT", None)
        environment.pop("MCP_SECRETS_STRICT", None)
        if strict:
            environment["STRICT"] = "1"
    environment.pop("DRY_RUN", None)
    if dry_run:
        environment["DRY_RUN"] = "1"

    if full_output:
        try:
            completed = subprocess.run(
                ["make", target],
                cwd=root,
                env=environment,
                check=False,
                shell=False,
            )
        except OSError as error:
            raise BackendExecutionError("make could not be executed") from error
        return completed.returncode

    return _run_make_target_summary(
        target,
        root=root,
        environment=environment,
        dry_run=dry_run,
        summary_label=summary_label,
        on_failure_note=on_failure_note,
    )
