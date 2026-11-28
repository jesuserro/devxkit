"""Read-only and protected mutative wrappers for dotfiles update."""

from typing import Annotated

import typer

from ..paths import DotfilesRootError
from .apply_flow import run_update_apply
from .wrappers import BackendExecutionError, run_make_target


def update(
    check: Annotated[
        bool,
        typer.Option("--check", help="Run the read-only update readiness backend."),
    ] = False,
    apply_update: Annotated[
        bool,
        typer.Option("--apply", help="Run the protected mutative update flow."),
    ] = False,
    yes: Annotated[
        bool,
        typer.Option(
            "--yes",
            help="Confirm the mutative update flow (required with --apply).",
        ),
    ] = False,
    full: Annotated[
        bool,
        typer.Option("--full", help="Show the complete backend output."),
    ] = False,
) -> None:
    """Run read-only update readiness checks or a protected mutative update."""
    if check and apply_update:
        typer.echo("ERROR: --check and --apply are mutually exclusive.", err=True)
        raise typer.Exit(code=2)

    if check:
        try:
            exit_code = run_make_target("update-check", full_output=full)
        except DotfilesRootError as error:
            typer.echo(f"ERROR: {error}", err=True)
            raise typer.Exit(code=2) from None
        except BackendExecutionError as error:
            typer.echo(f"ERROR: {error}", err=True)
            raise typer.Exit(code=127) from None

        if exit_code:
            raise typer.Exit(code=exit_code)
        return

    if apply_update:
        if not yes:
            typer.echo("Refusing to run mutative update without --yes.", err=True)
            typer.echo("Run: devxkit dotfiles update --apply --yes", err=True)
            raise typer.Exit(code=2)
        try:
            exit_code = run_update_apply(full_output=full)
        except DotfilesRootError as error:
            typer.echo(f"ERROR: {error}", err=True)
            raise typer.Exit(code=2) from None
        except BackendExecutionError as error:
            typer.echo(f"ERROR: {error}", err=True)
            raise typer.Exit(code=127) from None

        if exit_code:
            raise typer.Exit(code=exit_code)
        return

    typer.echo(
        "Only `devxkit dotfiles update --check` or `devxkit dotfiles update --apply` are valid.\n"
        "Run update readiness: devxkit dotfiles update --check\n"
        "Run mutative update:  devxkit dotfiles update --apply --yes",
        err=True,
    )
    raise typer.Exit(code=2)
