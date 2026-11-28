"""Read-only secrets readiness commands."""

from typing import Annotated

import typer

from ..paths import DotfilesRootError
from .wrappers import BackendExecutionError, run_make_target

app = typer.Typer(help="Run read-only secrets readiness checks.", no_args_is_help=True)


@app.command()
def check(
    strict: Annotated[
        bool,
        typer.Option("--strict", help="Enable the backend's strict readiness policy."),
    ] = False,
    full: Annotated[
        bool,
        typer.Option("--full", help="Show the complete backend output."),
    ] = False,
    ci: Annotated[
        bool,
        typer.Option(
            "--ci",
            help="Run the CI-safe secrets contract check (fixtures only; not local readiness).",
        ),
    ] = False,
) -> None:
    """Delegate to the canonical secrets-check backend."""
    if ci and strict:
        typer.echo(
            "ERROR: --ci already runs the CI-safe fixture in strict mode; "
            "do not combine it with --strict.",
            err=True,
        )
        raise typer.Exit(code=2)

    target = "secrets-check-ci" if ci else "secrets-check"
    try:
        exit_code = run_make_target(target, strict=strict, full_output=full)
    except DotfilesRootError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=2) from None
    except BackendExecutionError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=127) from None
    if exit_code:
        raise typer.Exit(code=exit_code)
