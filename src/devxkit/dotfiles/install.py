"""Read-only wrapper for the canonical dotfiles install readiness check."""

from typing import Annotated

import typer

from ..paths import DotfilesRootError
from .wrappers import BackendExecutionError, run_make_target


def install(
    check: Annotated[
        bool,
        typer.Option("--check", help="Run the read-only install readiness backend."),
    ] = False,
    full: Annotated[
        bool,
        typer.Option("--full", help="Show the complete backend output."),
    ] = False,
) -> None:
    """Run the read-only dotfiles install readiness check."""
    if not check:
        typer.echo(
            "Only `devxkit dotfiles install --check` is implemented for now.",
            err=True,
        )
        raise typer.Exit(code=2)

    try:
        exit_code = run_make_target("install-check", full_output=full)
    except DotfilesRootError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=2) from None
    except BackendExecutionError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=127) from None

    if exit_code:
        raise typer.Exit(code=exit_code)
