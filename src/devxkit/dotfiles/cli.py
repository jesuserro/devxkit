"""Typer commands for central dotfiles diagnostics."""

from pathlib import Path
from typing import Annotated

import typer

from ..paths import DotfilesRootError, resolve_dotfiles_root
from .apply_scripts import apply_scripts
from .doctor import collect_checks
from .install import install
from .mise import app as mise_app
from .models import CheckResult, CheckState
from .secrets import app as secrets_app
from .testing import app as test_app
from .update import update
from .windows_powershell import windows_powershell
from .winget import winget_console
from .winget_exec import winget_exec

app = typer.Typer(
    help="Inspect retained Dotfiles compatibility integrations for WorkstationKit.",
    no_args_is_help=True,
)
app.add_typer(mise_app, name="mise")
app.add_typer(secrets_app, name="secrets")
app.add_typer(test_app, name="test")
app.command(name="install")(install)
app.command(name="update")(update)
app.command(name="apply-scripts")(apply_scripts)
app.command(name="windows-powershell")(windows_powershell)
app.command(name="winget-console", hidden=True)(winget_console)
app.command(name="winget-exec", hidden=True)(winget_exec)


def _render_results(results: list[CheckResult]) -> None:
    for result in results:
        typer.echo(f"{result.state.value:<5} {result.message}")
        if result.detail:
            for line in result.detail.splitlines():
                typer.echo(f"      {line}")

    counts = {state: sum(result.state == state for result in results) for state in CheckState}
    typer.echo("")
    typer.echo(
        f"Summary: {counts[CheckState.OK]} OK, "
        f"{counts[CheckState.WARN]} WARN, {counts[CheckState.FAIL]} FAIL"
    )


@app.command()
def doctor(
    strict: Annotated[
        bool,
        typer.Option("--strict", help="Return failure when any readiness warning is present."),
    ] = False,
) -> None:
    """Run read-only readiness checks for the retained legacy backend."""
    try:
        root = resolve_dotfiles_root()
    except DotfilesRootError as error:
        results = [
            CheckResult(
                name="workstationkit-root",
                state=CheckState.FAIL,
                message=f"WorkstationKit compatibility backend is unavailable: {error}",
            )
        ]
    else:
        results = collect_checks(root, Path.home())

    _render_results(results)
    has_failures = any(result.state == CheckState.FAIL for result in results)
    has_warnings = any(result.state == CheckState.WARN for result in results)
    if has_failures or (strict and has_warnings):
        raise typer.Exit(code=1)
