"""CLI commands for local backend usage history."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Annotated

import typer

from ..output import JSON_OUTPUT_OPTION, echo_json
from .config import AgentConfigError, load_agent_config
from .github import git_root
from .usage import (
    DEFAULT_USAGE_HISTORY_LIMIT,
    BackendUsageEvent,
    UsageTimeWindowError,
    aggregate_backend_usage_grand_total,
    aggregate_backend_usage_totals,
    backend_usage_export_csv,
    backend_usage_export_json,
    backend_usage_totals_to_json,
    find_backend_usage_history,
    render_usage_history,
    render_usage_totals,
    resolve_usage_time_window,
)

usage_app = typer.Typer(
    help="Inspect local backend usage captured in agent runs.", no_args_is_help=True
)


def _resolve_time_filters(
    since: str | None,
    until: str | None,
    last: str | None,
) -> tuple[datetime | None, datetime | None]:
    try:
        return resolve_usage_time_window(since=since, until=until, last=last)
    except UsageTimeWindowError as error:
        raise typer.BadParameter(str(error)) from None


def _load_usage_events(
    *,
    issue: int | None,
    backend: str | None,
    since: str | None,
    until: str | None,
    last: str | None,
    limit: int | None = None,
) -> tuple[Path, list[BackendUsageEvent]]:
    root = git_root(Path.cwd())
    config = load_agent_config(root)
    agent_runs_dir = root / config.runs_dir
    normalized_backend = backend.strip() if backend else None
    if backend is not None and not normalized_backend:
        raise typer.BadParameter("backend must be a non-empty string")

    since_dt, until_dt = _resolve_time_filters(since, until, last)
    events = find_backend_usage_history(
        agent_runs_dir,
        issue=issue,
        backend=normalized_backend,
        limit=limit,
        since=since_dt,
        until=until_dt,
    )
    return root, events


@usage_app.command(name="history")
def usage_history_command(
    issue: Annotated[
        int | None,
        typer.Option("--issue", min=1, help="Filter to a single issue number."),
    ] = None,
    backend: Annotated[
        str | None,
        typer.Option("--backend", help="Filter to a backend name from the registry."),
    ] = None,
    since: Annotated[
        str | None,
        typer.Option("--since", help="Include events on or after YYYY-MM-DD."),
    ] = None,
    until: Annotated[
        str | None,
        typer.Option("--until", help="Include events on or before YYYY-MM-DD."),
    ] = None,
    last: Annotated[
        str | None,
        typer.Option("--last", help="Include events from the last duration, e.g. 7d."),
    ] = None,
    limit: Annotated[
        int,
        typer.Option("--limit", min=1, help="Maximum number of events to show."),
    ] = DEFAULT_USAGE_HISTORY_LIMIT,
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """List local backend usage events from .agent-runs agent-run.json files."""
    try:
        root, events = _load_usage_events(
            issue=issue,
            backend=backend,
            since=since,
            until=until,
            last=last,
            limit=limit,
        )
        if json_output:
            echo_json(backend_usage_export_json(events, root=root))
            return

        typer.echo(render_usage_history(events, root=root), nl=False)
    except AgentConfigError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=1) from None


@usage_app.command(name="totals")
def usage_totals_command(
    issue: Annotated[
        int | None,
        typer.Option("--issue", min=1, help="Filter to a single issue number."),
    ] = None,
    backend: Annotated[
        str | None,
        typer.Option("--backend", help="Filter to a backend name from the registry."),
    ] = None,
    since: Annotated[
        str | None,
        typer.Option("--since", help="Include events on or after YYYY-MM-DD."),
    ] = None,
    until: Annotated[
        str | None,
        typer.Option("--until", help="Include events on or before YYYY-MM-DD."),
    ] = None,
    last: Annotated[
        str | None,
        typer.Option("--last", help="Include events from the last duration, e.g. 7d."),
    ] = None,
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """Sum local backend usage events grouped by backend."""
    try:
        _root, events = _load_usage_events(
            issue=issue,
            backend=backend,
            since=since,
            until=until,
            last=last,
        )
        totals = aggregate_backend_usage_totals(events)
        grand_total = aggregate_backend_usage_grand_total(totals)

        if json_output:
            echo_json(backend_usage_totals_to_json(totals, grand_total=grand_total))
            return

        typer.echo(render_usage_totals(totals, grand_total=grand_total), nl=False)
    except AgentConfigError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=1) from None


@usage_app.command(name="export")
def usage_export_command(
    export_format: Annotated[
        str,
        typer.Option(
            "--format",
            help="Output format: json or csv.",
            show_default=True,
        ),
    ] = "json",
    issue: Annotated[
        int | None,
        typer.Option("--issue", min=1, help="Filter to a single issue number."),
    ] = None,
    backend: Annotated[
        str | None,
        typer.Option("--backend", help="Filter to a backend name from the registry."),
    ] = None,
    since: Annotated[
        str | None,
        typer.Option("--since", help="Include events on or after YYYY-MM-DD."),
    ] = None,
    until: Annotated[
        str | None,
        typer.Option("--until", help="Include events on or before YYYY-MM-DD."),
    ] = None,
    last: Annotated[
        str | None,
        typer.Option("--last", help="Include events from the last duration, e.g. 7d."),
    ] = None,
) -> None:
    """Export local backend usage events as JSON or CSV."""
    normalized_format = export_format.lower()
    if normalized_format not in {"json", "csv"}:
        raise typer.BadParameter("format must be json or csv")

    try:
        root, events = _load_usage_events(
            issue=issue,
            backend=backend,
            since=since,
            until=until,
            last=last,
            limit=None,
        )
        if normalized_format == "json":
            echo_json(backend_usage_export_json(events, root=root))
            return

        typer.echo(backend_usage_export_csv(events, root=root), nl=False)
    except AgentConfigError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=1) from None
