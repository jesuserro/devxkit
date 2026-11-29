"""``devxkit dashboard``: read-only operational HTML dashboard.

CLI-first renderer over the existing typed ecosystem snapshot (#23). The only
data source is that snapshot; collection stays read-only and offline by
default. The output is a private, owner-only, standalone HTML file: no web
server, no framework, no external font/CDN/tracking/network reference, and no
browser is opened automatically.
"""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Annotated

import typer

from devxkit.gitnexus.inventory import InventoryError, load_inventory

from ..ecosystem import snapshot
from ..ecosystem.repo import Options
from .render import DASHBOARD_GENERATOR, render_dashboard
from .writer import OutputError, default_output_path, write_owner_only

app = typer.Typer(
    help="Read-only operational dashboard over the typed ecosystem snapshot.",
    no_args_is_help=True,
)


@app.command("build")
def build_command(
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            help="Output HTML path (default: private DevXKit XDG state directory).",
        ),
    ] = None,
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
) -> None:
    """Build one static HTML dashboard from the typed ecosystem snapshot.

    The snapshot is the single data source; collection is read-only and
    offline unless ``--network``/``--quota`` opt in. Local paths are never
    collected for the page. The output file is written atomically with
    owner-only permissions; a symlinked or non-regular target is refused.
    No browser is opened. Exit: 0 complete, 2 inventory/output error,
    3 the dashboard was written but at least one source reported an error.
    """
    target = output or default_output_path()
    try:
        repo_inventory = load_inventory(inventory)
        repo_inventory.select(repo)  # validate requested names before collecting
    except InventoryError as error:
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
            include_paths=False,
        ),
        quota=quota,
    )
    try:
        written = write_owner_only(target, render_dashboard(payload))
    except OutputError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=2) from None
    refresh_args: list[str] = [*DASHBOARD_GENERATOR.split()]
    refresh_args.extend(["--output", written["path"]])
    refresh_args.extend(["--inventory", str(repo_inventory.source.absolute())])
    for name in repo or []:
        refresh_args.extend(["--repo", name])
    if network:
        refresh_args.append("--network")
    if quota:
        refresh_args.append("--quota")
    refresh_args.extend(["--timeout", str(timeout)])
    for flag, value in (
        ("--evidence-dir", evidence_dir),
        ("--ledger-dir", ledger_dir),
        ("--route-state-dir", route_state_dir),
    ):
        if value is not None:
            refresh_args.extend([flag, str(value.absolute())])
    refresh = shlex.join(refresh_args)
    typer.echo(f"Dashboard written to {written['path']} ({written['bytes']} bytes, owner-only)")
    typer.echo(f"Refresh by re-running: {refresh}")
    if not payload["complete"]:
        typer.echo(
            f"Partial: {payload['error_sources']} source error(s); "
            "the page labels them explicitly.",
            err=True,
        )
        raise typer.Exit(code=3)


__all__ = ["app"]
