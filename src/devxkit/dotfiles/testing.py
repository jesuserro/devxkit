"""Read-only wrappers for canonical dotfiles test targets."""

from typing import Annotated

import typer

from ..paths import DotfilesRootError
from .wrappers import BackendExecutionError, run_make_target

app = typer.Typer(help="Run safe dotfiles validation targets.", no_args_is_help=True)


@app.command()
def fast(
    full: Annotated[
        bool,
        typer.Option("--full", help="Show the complete backend output."),
    ] = False,
) -> None:
    """Run the fast dotfiles validation target."""
    try:
        exit_code = run_make_target(
            "test-fast",
            isolate_virtualenv=True,
            full_output=full,
        )
    except DotfilesRootError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=2) from None
    except BackendExecutionError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=127) from None

    if exit_code:
        raise typer.Exit(code=exit_code)
