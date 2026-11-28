"""mise readiness checks and bounded mise-install."""

from typing import Annotated

import typer

from ..paths import DotfilesRootError
from .wrappers import BackendExecutionError, run_make_target

app = typer.Typer(
    help="mise readiness checks and bounded mise-install.",
    no_args_is_help=True,
)

PREFLIGHT_TARGET = "mise-check"
INSTALL_TARGET = "mise-install"
PREFLIGHT_FAILURE_NOTE = "install backend not executed"


def _run_install_backend(*, dry_run: bool, full_output: bool) -> int:
    return run_make_target(
        INSTALL_TARGET,
        dry_run=dry_run,
        full_output=full_output,
    )


def _run_preflight(*, full_output: bool) -> int:
    return run_make_target(
        PREFLIGHT_TARGET,
        full_output=full_output,
        summary_label="Preflight",
        on_failure_note=PREFLIGHT_FAILURE_NOTE,
    )


@app.command()
def check(
    full: Annotated[
        bool,
        typer.Option("--full", help="Show the complete backend output."),
    ] = False,
) -> None:
    """Delegate to the canonical mise-check backend."""
    try:
        exit_code = run_make_target(PREFLIGHT_TARGET, full_output=full)
    except DotfilesRootError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=2) from None
    except BackendExecutionError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=127) from None
    if exit_code:
        raise typer.Exit(code=exit_code)


@app.command()
def install(
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Plan only; pass DRY_RUN=1 to the backend."),
    ] = False,
    yes: Annotated[
        bool,
        typer.Option(
            "--yes",
            help="Confirm real installation of mise-managed tools (human-only).",
        ),
    ] = False,
    preflight: Annotated[
        bool,
        typer.Option(
            "--preflight",
            help="Run make mise-check before install; skip install if check fails.",
        ),
    ] = False,
    full: Annotated[
        bool,
        typer.Option("--full", help="Show the complete backend output."),
    ] = False,
) -> None:
    """Install pinned mise tools or dry-run by default."""
    if dry_run and yes:
        typer.echo("`--dry-run` and `--yes` are mutually exclusive.", err=True)
        raise typer.Exit(code=2)

    execute_dry_run = not yes
    try:
        if preflight:
            preflight_exit = _run_preflight(full_output=full)
            if preflight_exit:
                raise typer.Exit(code=preflight_exit)
        exit_code = _run_install_backend(dry_run=execute_dry_run, full_output=full)
    except DotfilesRootError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=2) from None
    except BackendExecutionError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=127) from None
    if exit_code:
        raise typer.Exit(code=exit_code)
