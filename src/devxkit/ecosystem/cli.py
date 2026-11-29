"""``devxkit ecosystem``: one bounded, read-only snapshot over the explicit inventory."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from devxkit.gitnexus.inventory import InventoryError, load_inventory
from devxkit.output import JSON_OUTPUT_OPTION, echo_json

from . import snapshot
from .repo import Options

app = typer.Typer(
    help="Read-only cross-project ecosystem snapshot from an explicit repo inventory.",
    no_args_is_help=True,
)


@app.command("status")
def status_command(
    inventory: Annotated[
        Path | None,
        typer.Option(
            "--inventory",
            help="Repo inventory TOML (default: $DEVXKIT_REPOS_FILE or XDG devxkit/repos.toml).",
        ),
    ] = None,
    repo: Annotated[
        list[str] | None,
        typer.Option("--repo", help="Inventory repository name; repeatable (default: all)."),
    ] = None,
    network: Annotated[
        bool,
        typer.Option(
            "--network",
            help="Opt in to GitHub reads: hosted checks for exact HEAD, release state, open tasks.",
        ),
    ] = False,
    quota: Annotated[
        bool,
        typer.Option(
            "--quota",
            help="Opt in to native provider quota probes (no model turn, no credential read).",
        ),
    ] = False,
    include_paths: Annotated[
        bool,
        typer.Option(
            "--include-paths",
            help="Include local paths and process ids (omitted by default).",
        ),
    ] = False,
    timeout: Annotated[
        float, typer.Option("--timeout", min=1, max=60, help="Per probe timeout in seconds.")
    ] = 20.0,
    evidence_dir: Annotated[
        Path | None,
        typer.Option("--evidence-dir", help="Local CI evidence base (default: XDG state)."),
    ] = None,
    ledger_dir: Annotated[
        Path | None,
        typer.Option("--ledger-dir", help="Event ledger base (default: XDG state)."),
    ] = None,
    route_state_dir: Annotated[
        Path | None,
        typer.Option("--route-state-dir", help="Reservation state base (default: XDG state)."),
    ] = None,
    as_json: JSON_OUTPUT_OPTION = False,
) -> None:
    """Collect per-repository and host facts, each with its own status and timestamp.

    Offline by default: no fetch, no network, no model turn, no service
    connection. Unknown, stale and error states are explicit and never imply
    availability. Exit: 0 complete, 2 inventory/usage error, 3 at least one
    source reported an error (the rest of the snapshot is still present).
    """
    try:
        repo_inventory = load_inventory(inventory)
        repo_inventory.select(repo)  # validate requested names before collecting
    except InventoryError as error:
        if as_json:
            echo_json(snapshot.failed_inventory_snapshot(error), sort_keys=True)
        else:
            typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=2) from None
    payload = snapshot.build_snapshot(
        repo_inventory,
        names=repo,
        opts=Options(
            network=network,
            timeout=timeout,
            evidence_dir=evidence_dir,
            ledger_dir=ledger_dir,
            route_state_dir=route_state_dir,
            include_paths=include_paths,
        ),
        quota=quota,
    )
    if as_json:
        echo_json(payload, sort_keys=True)
    else:
        typer.echo(snapshot.render_snapshot(payload), nl=False)
    if not payload["complete"]:
        raise typer.Exit(code=3)
