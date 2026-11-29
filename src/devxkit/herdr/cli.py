"""CLI for the DevXKit-owned Herdr integration."""

from __future__ import annotations

import json
from typing import Annotated

import typer

from ..output import JSON_OUTPUT_OPTION
from .distribution import (
    HerdrDistributionError,
    canonical_cockpit_source,
    inspect_cockpit,
    reconcile_cockpit,
    status_payload,
)
from .observe import discover_observations, sync_observers
from .panes import collect_panes

app = typer.Typer(help="Manage DevXKit-owned Herdr integrations.", no_args_is_help=True)
cockpit_app = typer.Typer(
    help="Inspect or link the jesuserro-cockpit plugin.", no_args_is_help=True
)
app.add_typer(cockpit_app, name="cockpit")


@cockpit_app.command("status")
def status_command(json_output: JSON_OUTPUT_OPTION = False) -> None:
    """Inspect the cockpit registration without changing Herdr state."""
    try:
        source = canonical_cockpit_source()
        status = inspect_cockpit(source=source)
    except HerdrDistributionError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    payload = status_payload(status)
    if json_output:
        typer.echo(json.dumps(payload, indent=2, sort_keys=True))
        return
    _render_status(payload)
    if payload.get("next_action"):
        typer.echo(f"Next: {payload['next_action']} (--dry-run first; status never mutates)")


@cockpit_app.command("panes")
def panes_command(
    session: Annotated[
        str | None,
        typer.Option("--session", help="Named Herdr session (default: the default socket)."),
    ] = None,
    read: Annotated[
        int,
        typer.Option("--read", help="Also show the last N redacted output lines per pane."),
    ] = 0,
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """List live panes with exact cwd/worktree identity (read-only; never starts Herdr)."""
    try:
        snapshot = collect_panes(session=session, read_lines=read)
    except HerdrDistributionError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    if json_output:
        typer.echo(json.dumps(snapshot, indent=2, ensure_ascii=False, sort_keys=True))
    elif snapshot["server"] != "running":
        typer.echo("Herdr server: not running")
    else:
        for pane in snapshot["panes"]:
            kind = "worktree" if pane["worktree"] else ("repo" if pane["repo_root"] else "no-repo")
            typer.echo(
                f"{pane['pane_id']}  state={pane['state']}  agent={pane['agent'] or '-'}  "
                f"{kind}  {pane['repo_root'] or pane['cwd'] or '?'}"
            )
            if pane["tail_hint"]:
                typer.echo(f"    tail: {pane['tail_hint']}")
            for line in pane.get("output", []):
                typer.echo(f"    | {line}")
    if snapshot["server"] != "running":
        raise typer.Exit(code=3)


@cockpit_app.command("observe")
def observe_command(
    session: Annotated[
        str | None,
        typer.Option("--session", help="Named Herdr session (default: the default socket)."),
    ] = None,
    cwd: Annotated[
        str | None,
        typer.Option("--cwd", help="Project/worktree to discover (default: current directory)."),
    ] = None,
    all_projects: Annotated[
        bool,
        typer.Option("--all", help="Discover verifiable agents across all local projects."),
    ] = False,
    lines: Annotated[
        int, typer.Option("--lines", help="Sanitized history lines per observer.")
    ] = 80,
    timeout: Annotated[
        int,
        typer.Option("--timeout", help="Bounded observer lifetime in seconds (max 3600)."),
    ] = 600,
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """Discover and sync non-owning panes for externally launched agents."""
    try:
        observations, unresolved = discover_observations(cwd=cwd, all_projects=all_projects)
        snapshot = sync_observers(
            observations,
            unresolved,
            session=session,
            lines=lines,
            timeout=timeout,
        )
    except HerdrDistributionError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    if json_output:
        typer.echo(json.dumps(snapshot, indent=2, ensure_ascii=False, sort_keys=True))
    else:
        typer.echo(f"Herdr server: {snapshot['server']}")
        for observer in snapshot["observers"]:
            typer.echo(
                f"{observer['action']}: external={observer['external_identity']} "
                f"pane={observer['pane_id'] or '-'}"
            )
        for item in snapshot["unresolved"]:
            typer.echo(
                f"unknown: {item['agent']} {item['identity']} cwd={item['cwd'] or '?'} — "
                f"{item['reason']}"
            )
        typer.echo(snapshot["completion_semantics"])
    if snapshot["server"] != "running" or (not snapshot["observers"] and unresolved):
        raise typer.Exit(code=3)


@cockpit_app.command("link")
def link_command(
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Report reconciliation without changing Herdr state."),
    ] = False,
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """Idempotently link and enable the DevXKit-owned cockpit source."""
    try:
        source = canonical_cockpit_source()
        result = reconcile_cockpit(source=source, dry_run=dry_run)
    except HerdrDistributionError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    payload = {
        "action": result.action,
        "dry_run": result.dry_run,
        "previous_state": result.previous_state,
        "bridge_readiness": result.bridge_readiness,
        "readiness_message": result.readiness_message,
        **status_payload(result.status),
    }
    if json_output:
        typer.echo(json.dumps(payload, indent=2, sort_keys=True))
        return
    typer.echo(f"Action: {result.action}")
    _render_status(payload)
    typer.echo(f"Bridge readiness: {result.bridge_readiness}")
    typer.echo(f"Next: {result.readiness_message}")


def _render_status(payload: dict[str, object]) -> None:
    typer.echo(f"State: {payload['state']}")
    typer.echo(f"Source: {payload['source']}")
    registered = payload.get("registered_source") or "not linked"
    typer.echo(f"Registered source: {registered}")
    typer.echo(f"Details: {payload['message']}")
