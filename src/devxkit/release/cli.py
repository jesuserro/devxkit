"""Typer commands for governed release planning and publication."""

from pathlib import Path
from typing import Annotated

import typer

from .core import (
    ReleaseError,
    ReleaseState,
    build_release_plan,
    execute_release_plan,
    render_release_plan,
)

app = typer.Typer(
    help="Plan releases read-only and publish them through protected git + gh operations.",
    no_args_is_help=True,
)

TaggerNoreply = Annotated[
    bool,
    typer.Option(
        "--tagger-noreply",
        help=(
            "Sign the annotated tag with the authenticated GitHub account's noreply "
            "address for this command only; Git configuration is not modified."
        ),
    ),
]
RecoverRejectedTag = Annotated[
    str | None,
    typer.Option(
        "--recover-rejected-tag",
        metavar="OBJECT",
        help=(
            "Full object name of one inspected unpublished local tag whose tagger is "
            "not a GitHub noreply (GH007). Only that exact object is replaced, after "
            "compare-and-swap verification. Published tags are never deleted or rewritten."
        ),
    ),
]


def _build(version: str, *, tagger_noreply: bool, recover_rejected_tag: str | None):
    try:
        return build_release_plan(
            Path.cwd(),
            version,
            tagger_noreply=tagger_noreply,
            recover_rejected_tag=recover_rejected_tag,
        )
    except ReleaseError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=2) from None


@app.command("plan")
def plan_command(
    version: Annotated[
        str,
        typer.Option("--version", help="Stable numeric SemVer (MAJOR.MINOR.PATCH)."),
    ],
    tagger_noreply: TaggerNoreply = False,
    recover_rejected_tag: RecoverRejectedTag = None,
) -> None:
    """Inspect release readiness without mutating Git, GitHub, or files."""
    plan = _build(version, tagger_noreply=tagger_noreply, recover_rejected_tag=recover_rejected_tag)
    typer.echo(render_release_plan(plan), nl=False)
    if not plan.can_create and plan.state is not ReleaseState.ALREADY_RELEASED:
        raise typer.Exit(code=1)


@app.command("create")
def create_command(
    version: Annotated[
        str,
        typer.Option("--version", help="Stable numeric SemVer (MAJOR.MINOR.PATCH)."),
    ],
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Print the release plan without any mutation."),
    ] = False,
    yes: Annotated[
        bool,
        typer.Option("--yes", help="Confirm real tag push and GitHub Release publication."),
    ] = False,
    tagger_noreply: TaggerNoreply = False,
    recover_rejected_tag: RecoverRejectedTag = None,
) -> None:
    """Publish a governed release or preview it with --dry-run."""
    if dry_run and yes:
        typer.echo("ERROR: --dry-run and --yes are mutually exclusive.", err=True)
        raise typer.Exit(code=2)
    if not dry_run and not yes:
        typer.echo("Refusing to publish a release without --yes.", err=True)
        typer.echo(
            "Run read-only: devxkit release create --version X.Y.Z --dry-run",
            err=True,
        )
        raise typer.Exit(code=2)

    plan = _build(version, tagger_noreply=tagger_noreply, recover_rejected_tag=recover_rejected_tag)
    typer.echo(render_release_plan(plan), nl=False)
    if plan.state is ReleaseState.ALREADY_RELEASED:
        typer.echo(f"Already released: {plan.version.tag}; no operations performed.")
        return
    if not plan.can_create:
        raise typer.Exit(code=1)
    if dry_run:
        typer.echo("Dry-run complete; no operations performed.")
        return

    try:
        executed = execute_release_plan(plan)
    except ReleaseError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=1) from None
    typer.echo(f"Release created: {plan.version.tag} ({len(executed)} operations).")
