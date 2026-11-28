"""Typer commands for read-only database documentation snapshots."""

from datetime import UTC, datetime
from pathlib import Path

import typer

from .check import run_snapshot_check
from .config import ConfigError, discover_project_config
from .introspect import DatabaseIntrospectionError
from .snapshot_run import run_db_snapshot

app = typer.Typer(help="Generate read-only database documentation.", no_args_is_help=True)


def _utc_timestamp() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


@app.command()
def snapshot(
    check: bool = typer.Option(
        False,
        "--check",
        help="Compare the live schema against docs/db/snapshot.json without writing files.",
    ),
) -> None:
    """Introspect PostgreSQL and atomically write JSON, Markdown and Mermaid."""
    if check:
        exit_code = run_snapshot_check(Path.cwd(), generated_at=_utc_timestamp())
        raise typer.Exit(code=exit_code)

    try:
        config_path = discover_project_config(Path.cwd())
        result = run_db_snapshot(config_path, generated_at=_utc_timestamp())
    except ConfigError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=2) from None
    except DatabaseIntrospectionError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=1) from None
    except OSError:
        typer.echo("ERROR: unable to write database snapshot artifacts", err=True)
        raise typer.Exit(code=1) from None

    typer.echo("Database snapshot written (read-only introspection):")
    for path in result.written:
        typer.echo(f"- {path}")
