"""Check mode for database snapshot drift detection."""

from __future__ import annotations

from pathlib import Path

import typer

from .compare import SnapshotLoadError, compare_snapshots, format_diff_summary, load_snapshot_file
from .config import (
    ConfigError,
    ProjectDbConfig,
    discover_project_config,
    load_project_db_config,
    resolve_database_dsn,
)
from .introspect import DatabaseIntrospectionError, introspect_database


def snapshot_json_relative_path(config: ProjectDbConfig) -> str:
    snapshot_path = config.output_dir / "snapshot.json"
    try:
        return snapshot_path.relative_to(config.project_root).as_posix()
    except ValueError:
        return snapshot_path.name


def run_snapshot_check(cwd: Path, *, generated_at: str) -> int:
    """Compare live schema introspection against the committed snapshot file."""
    try:
        config_path = discover_project_config(cwd)
        config = load_project_db_config(config_path)
        dsn = resolve_database_dsn(config)
    except ConfigError as error:
        typer.echo(f"ERROR: {error}", err=True)
        return 2

    relative_snapshot = snapshot_json_relative_path(config)
    snapshot_path = config.output_dir / "snapshot.json"
    if not snapshot_path.is_file():
        typer.echo("Database snapshot check: FAIL")
        typer.echo(f"Missing snapshot file: {relative_snapshot}")
        typer.echo("Run: devxkit db snapshot")
        return 1

    try:
        committed = load_snapshot_file(snapshot_path)
    except SnapshotLoadError:
        typer.echo("Database snapshot check: FAIL")
        typer.echo(f"Invalid snapshot file: {relative_snapshot}")
        return 1

    try:
        current = introspect_database(
            dsn=dsn,
            config=config,
            project_name=config.project_name,
            generated_at=generated_at,
        )
    except DatabaseIntrospectionError:
        typer.echo("ERROR: database connection or introspection failed", err=True)
        return 1

    diff = compare_snapshots(committed, current)
    if diff is None:
        typer.echo("Database snapshot check: OK")
        typer.echo(f"Current schema matches {relative_snapshot}")
        typer.echo("Result: PASS")
        return 0

    typer.echo("Database snapshot check: FAIL")
    typer.echo(f"Current schema differs from {relative_snapshot}")
    typer.echo("")
    typer.echo("Summary:")
    for line in format_diff_summary(diff):
        typer.echo(line)
    typer.echo("")
    typer.echo("Run: devxkit db snapshot")
    return 1
