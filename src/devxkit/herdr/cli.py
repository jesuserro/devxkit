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
