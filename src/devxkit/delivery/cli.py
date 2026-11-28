"""Delivery Intelligence CLI: exact-HEAD validation/CI/release readiness."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from devxkit.output import JSON_OUTPUT_OPTION, echo_json

from .status import build_delivery_status_json, build_delivery_status_report, render_delivery_status

app = typer.Typer(
    help="Read-only exact-HEAD validation, CI and release readiness.",
    no_args_is_help=True,
)


@app.command("status")
def status_command(
    ci: Annotated[
        bool,
        typer.Option(
            "--ci",
            help="Query GitHub release/CI state (network contact is explicit).",
        ),
    ] = False,
    as_json: JSON_OUTPUT_OPTION = False,
) -> None:
    """Report exact-HEAD delivery readiness without mutating anything.

    By default the report uses only local Git and file evidence. Pass ``--ci``
    to also inspect remote GitHub release state. ``not_ready`` exits 1;
    ``unknown`` (unverified evidence) and ``ready`` exit 0. Static validation
    assessment never implies local tests were executed.
    """
    report = build_delivery_status_report(Path.cwd(), query_ci=ci)
    if as_json:
        echo_json(build_delivery_status_json(report), sort_keys=True)
        if report.readiness == "not_ready":
            raise typer.Exit(code=1)
        return

    typer.echo(render_delivery_status(report), nl=False)
    if report.readiness == "not_ready":
        raise typer.Exit(code=1)
