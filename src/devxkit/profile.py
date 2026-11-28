"""Typer commands delegating to the canonical shell profile implementation."""

import typer

from .paths import DotfilesRootError, resolve_profile_script
from .shell import run_command

app = typer.Typer(
    help="Retained profile compatibility commands (not WorkstationKit activation).",
    no_args_is_help=True,
)


def _run_profile_script(name: str) -> None:
    try:
        root, script = resolve_profile_script(name)
    except DotfilesRootError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=2) from None

    exit_code = run_command([str(script)], cwd=root)
    if exit_code:
        raise typer.Exit(code=exit_code)


@app.command()
def current() -> None:
    """Run the retired profile-current compatibility script when explicitly available."""
    _run_profile_script("profile-current.sh")


@app.command()
def doctor() -> None:
    """Run the retired read-only profile diagnostic when explicitly available."""
    _run_profile_script("profile-doctor.sh")
