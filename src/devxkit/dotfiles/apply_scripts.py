"""Protected scoped Chezmoi scripts apply for dotfiles checkout sync."""

from typing import Annotated

import typer

from ..paths import DotfilesRootError
from .apply_flow import run_scoped_scripts_apply
from .wrappers import BackendExecutionError


def apply_scripts(
    yes: Annotated[
        bool,
        typer.Option(
            "--yes",
            help="Confirm scoped git sync and Chezmoi scripts apply (human-only).",
        ),
    ] = False,
    full: Annotated[
        bool,
        typer.Option("--full", help="Show the complete backend output."),
    ] = False,
) -> None:
    """Run scoped git sync, Chezmoi scripts apply, and post-checks."""
    if not yes:
        typer.echo("Refusing to run scoped scripts apply without --yes.", err=True)
        typer.echo("Run: devxkit dotfiles apply-scripts --yes", err=True)
        raise typer.Exit(code=2)

    try:
        exit_code = run_scoped_scripts_apply(full_output=full)
    except DotfilesRootError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=2) from None
    except BackendExecutionError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=127) from None

    if exit_code:
        raise typer.Exit(code=exit_code)
