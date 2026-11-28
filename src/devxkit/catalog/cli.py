"""Catalog CLI: human/AI knowledge surface."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from ..output import render_json
from .discovery import build_catalog, catalog_to_dict
from .html import _render_text, render_html

app = typer.Typer(
    help="Human- and AI-facing searchable catalog of commands, capabilities, skills, and runbooks.",
    no_args_is_help=True,
)


@app.command("text")
def text_command() -> None:
    """Print a text catalog summary to stdout (read-only)."""
    catalog = build_catalog(Path.cwd())
    typer.echo(_render_text(catalog), nl=False)


@app.command("json")
def json_command() -> None:
    """Print the catalog as JSON to stdout (read-only)."""
    catalog = build_catalog(Path.cwd())
    typer.echo(render_json(catalog_to_dict(catalog), sort_keys=True), nl=False)


@app.command("export")
def export_command(
    output: Annotated[
        Path,
        typer.Argument(help="Path to write the standalone HTML catalog."),
    ],
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Preview the export without writing."),
    ] = False,
) -> None:
    """Export a self-contained searchable HTML catalog to an explicit path."""
    catalog = build_catalog(Path.cwd())
    html = render_html(catalog)
    if dry_run:
        typer.echo(f"Dry run: would write {len(html)} bytes to {output}")
        return
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(html, encoding="utf-8")
    typer.echo(f"Exported HTML catalog to {output}")
