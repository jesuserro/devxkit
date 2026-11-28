"""Knowledge Intelligence CLI: deterministic scoped source discovery."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from devxkit.output import JSON_OUTPUT_OPTION, echo_json

from .discovery import (
    build_knowledge_sources_json,
    discover_knowledge_sources,
    render_knowledge_sources,
)

app = typer.Typer(
    help="Deterministic discovery of docs, skills and context sources.",
    no_args_is_help=True,
)


@app.command("sources")
def sources_command(
    project_root: Annotated[
        Path | None,
        typer.Option(
            "--project-root",
            help="Project root to inspect (default: discover from current directory).",
            exists=True,
            file_okay=False,
            dir_okay=True,
            readable=True,
        ),
    ] = None,
    as_json: JSON_OUTPUT_OPTION = False,
) -> None:
    """List docs/skills/context sources with provenance and staleness.

    This command only reports what it finds; it never builds indexes implicitly.
    Run ``devxkit context build`` or ``devxkit skills install`` explicitly when
    you need derived artifacts.
    """
    start = project_root.expanduser().resolve() if project_root else Path.cwd()
    sources, aggregate = discover_knowledge_sources(start)
    if as_json:
        echo_json(build_knowledge_sources_json(sources, aggregate), sort_keys=True)
        return
    typer.echo(render_knowledge_sources(sources, aggregate), nl=False)
