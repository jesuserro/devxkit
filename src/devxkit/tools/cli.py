"""Toolchain visibility CLI (read-only)."""

from __future__ import annotations

from pathlib import Path

import typer

from devxkit.paths import maybe_workstationkit_root

from .status import build_toolchain_status, render_toolchain_status

app = typer.Typer(help="Inspect toolchain ownership and versions.", no_args_is_help=True)


@app.command("status")
def status_command() -> None:
    """Show uv-owned and optional mise-owned toolchain versions (offline, read-only)."""
    root = Path.cwd()
    dotfiles_root = maybe_workstationkit_root()
    report = build_toolchain_status(root, dotfiles_root)
    typer.echo(render_toolchain_status(report), nl=False)


def _resolve_root_for_tests(root: Path) -> Path:
    """Test helper hook — production uses Path.cwd()."""
    return root
