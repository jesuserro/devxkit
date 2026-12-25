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
from .usage_quota import (
    DEFAULT_DAYS,
    DEFAULT_STALE_AFTER_SECONDS,
    DEFAULT_TIMEOUT_SECONDS,
    MAX_TIMEOUT_SECONDS,
    PROVIDERS,
    build_inventory,
    render_inventory,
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


@usage_app.command(name="quota")
def usage_quota_command(
    provider: Annotated[
        str | None,
        typer.Option("--provider", help="One of: codex, claude, opencode, cursor."),
    ] = None,
    claude_log: Annotated[
        Path | None,
        typer.Option(
            "--claude-log",
            help="Explicit Claude stream-json log to read rate_limit_event status from.",
        ),
    ] = None,
    claude_statusline: Annotated[
        Path | None,
        typer.Option(
            "--claude-statusline",
            help="Explicit saved Claude status line stdin JSON to read rate_limits from.",
        ),
    ] = None,
    days: Annotated[
        int, typer.Option("--days", min=1, max=366, help="History window in days.")
    ] = DEFAULT_DAYS,
    timeout: Annotated[
        float,
        typer.Option(
            "--timeout",
            min=1,
            max=MAX_TIMEOUT_SECONDS,
            help="Per-source timeout in seconds.",
        ),
    ] = DEFAULT_TIMEOUT_SECONDS,
    stale_after: Annotated[
        int,
        typer.Option("--stale-after", min=1, help="Seconds after which a snapshot is stale."),
    ] = DEFAULT_STALE_AFTER_SECONDS,
    quota_axi: Annotated[
        bool,
        typer.Option(
            "--quota-axi",
            help=(
                "Opt in to one bounded call to an already-installed quota-axi "
                "(--no-credential-refresh --json --max-age 90s) for quotas without "
                "a native source. quota-axi delegates to existing vendor auth; "
                "DevXKit reads no credentials and installs nothing."
            ),
        ),
    ] = False,
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """Read-only provider quota, history, context and estimated-cost inventory.

    Never runs a model turn, reads credentials, or scrapes. Unsupported sources
    are reported as unknown.
    """
    if provider is not None and provider not in PROVIDERS:
        raise typer.BadParameter(f"provider must be one of: {', '.join(PROVIDERS)}")
    try:
        root: Path | None = git_root(Path.cwd())
    except Exception:
        root = None
    payload = build_inventory(
        providers=(provider,) if provider else PROVIDERS,
        claude_log=claude_log,
        claude_statusline=claude_statusline,
        days=days,
        timeout=timeout,
        stale_after=stale_after,
        root=root,
        quota_axi=quota_axi,
    )
    if json_output:
        echo_json(payload)
        return
    typer.echo(render_inventory(payload), nl=False)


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
