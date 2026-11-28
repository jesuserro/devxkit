"""Typer commands for generated repository context packs."""

from pathlib import Path
from typing import Annotated

import typer

from devxkit.db.config import ConfigError
from devxkit.db.introspect import DatabaseIntrospectionError

from .build import build_context
from .config import ContextConfigError
from .refresh import refresh_context

app = typer.Typer(help="Generate safe repository context packs.", no_args_is_help=True)

ProjectRootOption = Annotated[
    Path | None,
    typer.Option(
        "--project-root",
        help="Project root to inspect (default: discover from current directory).",
        exists=True,
        file_okay=False,
        dir_okay=True,
        readable=True,
    ),
]

DryRunOption = Annotated[
    bool,
    typer.Option(
        "--dry-run",
        help="Validate the plan without writing output.",
    ),
]


def _resolve_start(project_root: Path | None) -> Path:
    return project_root.expanduser().resolve() if project_root else Path.cwd()


@app.command("build")
def build_command(
    project_root: ProjectRootOption = None,
    dry_run: DryRunOption = False,
) -> None:
    """Generate `.agents/context/` without executing project code."""
    start = _resolve_start(project_root)
    try:
        result = build_context(start, dry_run=dry_run)
    except ContextConfigError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=2) from None
    except OSError:
        typer.echo("ERROR: unable to inspect or write repository context", err=True)
        raise typer.Exit(code=1) from None

    if dry_run:
        typer.echo(f"Context plan validated: {result.output_dir}")
        typer.echo(f"Project root: {result.project_root}")
        typer.echo(f"Would write {len(result.written)} files:")
        for path in result.written:
            typer.echo(f"  - {path.relative_to(result.project_root)}")
        typer.echo(f"Warnings: {len(result.warnings)}")
        return

    typer.echo(f"Context pack written: {result.output_dir}")
    typer.echo(f"Warnings: {len(result.warnings)}")


@app.command("refresh")
def refresh_command(
    project_root: ProjectRootOption = None,
    dry_run: DryRunOption = False,
) -> None:
    """Refresh live DB docs when configured, then regenerate `.agents/context/`."""
    start = _resolve_start(project_root)
    try:
        result = refresh_context(start, dry_run=dry_run)
    except ContextConfigError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=2) from None
    except ConfigError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=2) from None
    except DatabaseIntrospectionError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=1) from None
    except OSError:
        typer.echo("ERROR: unable to refresh repository context", err=True)
        raise typer.Exit(code=1) from None

    typer.echo(f"Refreshing context for: {result.project_root}")

    if result.db_enabled:
        label = "would run" if result.db_dry_run else "enabled"
        typer.echo(f"DB snapshot: {label} ([db].url_env = {result.url_env})")
        if result.db_dry_run:
            typer.echo("Database snapshot would write (read-only introspection):")
            for path in result.db_written:
                typer.echo(f"- {path}")
        elif result.db_written:
            typer.echo("Database snapshot written (read-only introspection):")
            for path in result.db_written:
                typer.echo(f"- {path}")
    else:
        typer.echo("DB snapshot: skipped ([db] not configured)")

    context = result.context
    if dry_run:
        typer.echo(f"Context plan validated: {context.output_dir}")
        typer.echo(f"Would write {len(context.written)} files:")
        for path in context.written:
            typer.echo(f"  - {path.relative_to(context.project_root)}")
    else:
        typer.echo(f"Context pack written: {context.output_dir}")

    typer.echo(f"Warnings: {len(context.warnings)}")
