"""Typer commands for GitNexus diagnostics and governed analyze."""

import os
import subprocess
import sys
from pathlib import Path

import typer

from ..assets import gitnexus_scripts_root
from ..compat import product_env
from ..output import JSON_OUTPUT_OPTION, render_json
from ..paths import DotfilesRootError
from ..shell import run_command
from .analyze_output import parse_gitnexus_output, render_default, render_verbose
from .freshness import (
    build_gitnexus_freshness,
    freshness_status_payload,
    render_gitnexus_status,
)
from .inventory import InventoryError, RepoEntry, RepoInventory, load_inventory
from .multi import (
    DEFAULT_REFRESH_TIMEOUT_SECONDS,
    MAX_REFRESH_TIMEOUT_SECONDS,
    build_refresh,
    build_status_all,
    render_refresh,
    render_status_all,
)

app = typer.Typer(
    help="GitNexus status, MCP diagnostics, explicit refresh, and pending refresh.",
    no_args_is_help=True,
)

_SCRIPT_NAMES = {
    "mcp-status": "gnx-mcp-status.sh",
    "mcp-dedupe": "gnx-mcp-dedupe.sh",
    "refresh-pending": "gnx-refresh-pending.sh",
    "analyze": "gnx-analyze-here.sh",
}


def _resolve_gitnexus_script(script_name: str) -> tuple[Path, Path]:
    override = product_env(os.environ, "DEVXKIT_DOTFILES_ROOT").strip()
    root = Path(override).expanduser().resolve() if override else gitnexus_scripts_root()
    script = root / "scripts" / script_name if override else root / script_name
    if not script.is_file():
        raise DotfilesRootError(f"required GitNexus script not found: {script}")
    return root, script


def _run_gitnexus_script(command_key: str, extra_args: list[str] | None = None) -> None:
    script_name = _SCRIPT_NAMES[command_key]
    try:
        root, script = _resolve_gitnexus_script(script_name)
    except DotfilesRootError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=2) from None

    argv = ["bash", str(script), *(extra_args or [])]
    # Packaged helpers act on the caller's repository (like ``analyze``); only the
    # legacy DEVXKIT_DOTFILES_ROOT override keeps running inside that checkout.
    cwd = root if product_env(os.environ, "DEVXKIT_DOTFILES_ROOT").strip() else None
    exit_code = run_command(argv, cwd=cwd)
    if exit_code:
        raise typer.Exit(code=exit_code)


def _combined_output(stdout: str, stderr: str) -> str:
    if stdout and stderr:
        stdout_suffix = "" if stdout.endswith("\n") else "\n"
        return f"{stdout}{stdout_suffix}{stderr}"
    return stdout or stderr


def _emit_rendered_lines(lines: list[str]) -> None:
    for line in lines:
        if line.startswith(("FAIL", "WARN", "ERROR")):
            print(line, file=sys.stderr)
        else:
            print(line)


def _run_gitnexus_analyze(*, verbose: bool = False, raw: bool = False) -> None:
    try:
        _, script = _resolve_gitnexus_script(_SCRIPT_NAMES["analyze"])
    except DotfilesRootError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=2) from None

    argv = ["bash", str(script)]

    if raw:
        exit_code = run_command(argv)
        if exit_code:
            raise typer.Exit(code=exit_code)
        return

    environment = os.environ.copy()
    environment["DEVXKIT_GITNEXUS_ANALYZE_QUIET"] = "1"

    completed = subprocess.run(
        argv,
        cwd=None,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        shell=False,
    )
    combined = _combined_output(completed.stdout or "", completed.stderr or "")
    exit_code = completed.returncode

    if exit_code != 0:
        print("FAIL  gitnexus analyze failed", file=sys.stderr)
        print(f"      exit_code: {exit_code}", file=sys.stderr)
        if combined:
            end = "" if combined.endswith("\n") else "\n"
            print(combined, file=sys.stderr, end=end)
        raise typer.Exit(code=exit_code)

    summary = parse_gitnexus_output(combined)
    if not summary.parsed:
        print("WARN  could not parse GitNexus summary; showing raw output")
        if combined:
            end = "" if combined.endswith("\n") else "\n"
            print(combined, end=end)
        return

    render = render_verbose if verbose else render_default
    _emit_rendered_lines(render(summary))


ALL_OPTION = typer.Option(False, "--all", help="Every repository in the explicit inventory.")
REPO_OPTION = typer.Option(
    None, "--repo", help="Inventory repository name (repeatable).", show_default=False
)
INVENTORY_OPTION = typer.Option(
    None,
    "--inventory",
    help=(
        "Repository inventory TOML (default: $DEVXKIT_REPOS_FILE or ~/.config/devxkit/repos.toml)."
    ),
    show_default=False,
)


def _select_inventory(
    all_repos: bool, repos: list[str] | None, inventory_path: Path | None
) -> tuple[RepoInventory, tuple[RepoEntry, ...]]:
    if all_repos and repos:
        raise InventoryError("use either --all or --repo, not both")
    inventory = load_inventory(inventory_path)
    return inventory, inventory.select(None if all_repos else repos)


@app.command("status")
def status_command(
    json_output: JSON_OUTPUT_OPTION = False,
    all_repos: bool = ALL_OPTION,
    repos: list[str] | None = REPO_OPTION,
    inventory_path: Path | None = INVENTORY_OPTION,
) -> None:
    """Report GitNexus index freshness (read-only; current repo, --repo or --all)."""
    if all_repos or repos:
        try:
            inventory, entries = _select_inventory(all_repos, repos, inventory_path)
        except InventoryError as error:
            typer.echo(f"ERROR: {error}", err=True)
            raise typer.Exit(code=2) from None
        generator = (
            "devxkit gitnexus status --all" if all_repos else "devxkit gitnexus status --repo"
        )
        payload = build_status_all(inventory, entries, generator=generator)
        rendered = render_json(payload) if json_output else render_status_all(payload)
        typer.echo(rendered, nl=False)
        return
    report = build_gitnexus_freshness(Path.cwd())
    if json_output:
        typer.echo(render_json(freshness_status_payload(report)), nl=False)
        return
    typer.echo(render_gitnexus_status(report), nl=False)


@app.command("refresh")
def refresh_command(
    json_output: JSON_OUTPUT_OPTION = False,
    all_repos: bool = ALL_OPTION,
    repos: list[str] | None = REPO_OPTION,
    inventory_path: Path | None = INVENTORY_OPTION,
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Report the per-repository decision without analyzing."
    ),
    timeout: float = typer.Option(
        DEFAULT_REFRESH_TIMEOUT_SECONDS,
        "--timeout",
        help=f"Seconds per repository analyzer (max {MAX_REFRESH_TIMEOUT_SECONDS:g}).",
    ),
) -> None:
    """Explicitly refresh drifted indexes in the inventory (--repo NAME or --all).

    Sequential; refreshes only an existing index whose repoPath is the
    inventory path, on a clean primary checkout of a named branch (and the
    optional local upstream ref), with commit/branch drift or a stale native
    analyzer (RUNNER_DRIFT), and a free per-index preflight. Never signals
    pre-existing processes or removes locks; only its own analyzer group is
    signalled on timeout. Exit: 0 fresh/refreshed, 1 refresh failed,
    2 usage/inventory, 3 refused or blocked.
    """
    if not (all_repos or repos):
        typer.echo("ERROR: refresh requires --repo NAME or --all (explicit scope)", err=True)
        raise typer.Exit(code=2)
    if not 0 < timeout <= MAX_REFRESH_TIMEOUT_SECONDS:
        typer.echo(f"ERROR: --timeout must be >0 and <= {MAX_REFRESH_TIMEOUT_SECONDS:g}", err=True)
        raise typer.Exit(code=2)
    try:
        inventory, entries = _select_inventory(all_repos, repos, inventory_path)
    except InventoryError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=2) from None
    generator = "devxkit gitnexus refresh --all" if all_repos else "devxkit gitnexus refresh --repo"
    payload, code = build_refresh(
        inventory, entries, generator=generator, dry_run=dry_run, timeout=timeout
    )
    rendered = render_json(payload) if json_output else render_refresh(payload)
    typer.echo(rendered, nl=False)
    if code:
        raise typer.Exit(code=code)


@app.command("mcp-status")
def mcp_status() -> None:
    """List live GitNexus MCP processes (read-only)."""
    _run_gitnexus_script("mcp-status")


@app.command("mcp-dedupe")
def mcp_dedupe() -> None:
    """Suggest safe dedupe for duplicate GitNexus MCP clients (read-only)."""
    _run_gitnexus_script("mcp-dedupe")


@app.command("refresh-pending")
def refresh_pending() -> None:
    """Run a pending refresh when this index is free (per-index evidence, no kill)."""
    _run_gitnexus_script("refresh-pending")


@app.command("analyze")
def analyze(
    verbose: bool = typer.Option(
        False,
        "--verbose",
        help="Show skipped file paths and informative GitNexus lines.",
    ),
    raw: bool = typer.Option(
        False,
        "--raw",
        help="Pass through backend output without filtering.",
    ),
) -> None:
    """Analyze the current repository with GitNexus (--skip-agents-md by default)."""
    _run_gitnexus_analyze(verbose=verbose and not raw, raw=raw)
