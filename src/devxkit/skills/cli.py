"""Typer commands for skill discovery and DevXKit-owned distribution."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal

import typer

from ..output import JSON_OUTPUT_OPTION
from .discovery import build_skills_index, filter_records, resolve_effective_skill
from .distribution import DistributionError, default_install_target, sync_devxkit_skills
from .doctor import build_doctor_report, doctor_exit_code
from .parse import parse_skill_file
from .render import (
    render_distribution,
    render_distribution_json,
    render_doctor,
    render_doctor_json,
    render_paths,
    render_paths_json,
    render_show_json,
    render_skills_list_json,
    render_skills_table,
)

app = typer.Typer(help="Discover and distribute DevXKit agent skills.", no_args_is_help=True)

SourceOption = Literal["all", "global", "local"]


def _run_distribution(target: Path, *, dry_run: bool, json_output: bool) -> None:
    try:
        result = sync_devxkit_skills(target, dry_run=dry_run)
    except DistributionError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    if json_output:
        typer.echo(render_distribution_json(result), nl=False)
    else:
        typer.echo(render_distribution(result), nl=False)
    if result.has_conflicts:
        raise typer.Exit(code=1)


@app.command("install")
def install_command(
    target: Annotated[
        Path | None,
        typer.Option("--target", help="Agent skill catalog (default: ~/.agents/skills)."),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Report reconciliation without writing."),
    ] = False,
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """Install packaged DevXKit skills into a workstation agent catalog."""
    _run_distribution(target or default_install_target(), dry_run=dry_run, json_output=json_output)


@app.command("export")
def export_command(
    destination: Annotated[Path, typer.Argument(help="Directory to receive DevXKit skills.")],
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Report reconciliation without writing."),
    ] = False,
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """Export packaged DevXKit skills to an explicit directory."""
    _run_distribution(destination, dry_run=dry_run, json_output=json_output)


@app.command("list")
def list_command(
    json_output: JSON_OUTPUT_OPTION = False,
    source: Annotated[
        SourceOption,
        typer.Option("--source", help="Filter by skill source."),
    ] = "all",
    category: Annotated[
        str | None,
        typer.Option("--category", help="Filter global skills by category."),
    ] = None,
) -> None:
    """List discovered skills from global and project-local sources."""
    index = build_skills_index(Path.cwd())
    records = filter_records(index.records, source=source, category=category)
    if json_output:
        typer.echo(render_skills_list_json(records, index), nl=False)
        return
    typer.echo(render_skills_table(records, index), nl=False)


@app.command("show")
def show_command(
    skill_id: Annotated[str, typer.Argument(help="Skill id to display.")],
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """Print the effective SKILL.md for a skill id."""
    index = build_skills_index(Path.cwd())
    record = resolve_effective_skill(index, skill_id)
    if record is None:
        typer.echo(f"Skill not found: {skill_id}", err=True)
        typer.echo("Run: devxkit skills list", err=True)
        raise typer.Exit(code=1)

    content = parse_skill_file(record.path).content
    if json_output:
        typer.echo(render_show_json(record, index, content), nl=False)
        return
    typer.echo(content, nl=False)


@app.command("doctor")
def doctor_command(
    json_output: JSON_OUTPUT_OPTION = False,
    strict: Annotated[
        bool,
        typer.Option("--strict", help="Treat warnings as failures."),
    ] = False,
) -> None:
    """Report skill discovery readiness for the current project."""
    report = build_doctor_report(Path.cwd())
    if json_output:
        typer.echo(render_doctor_json(report), nl=False)
    else:
        typer.echo(render_doctor(report), nl=False)
    exit_code = doctor_exit_code(report, strict=strict)
    if exit_code:
        raise typer.Exit(code=exit_code)


@app.command("paths")
def paths_command(
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """Show resolved skill discovery paths."""
    index = build_skills_index(Path.cwd())
    if json_output:
        typer.echo(render_paths_json(index.paths), nl=False)
        return
    typer.echo(render_paths(index), nl=False)
