"""Delivery Intelligence CLI: exact-HEAD validation/CI/release readiness."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import Annotated

import typer

from devxkit.delivery.gate import (
    DEFAULT_MAX_ATTEMPTS,
    DEFAULT_SENTINEL_CHECK,
    MAX_ATTEMPTS,
    MAX_INTERVAL_SECONDS,
    MIN_ATTEMPTS,
    MIN_INTERVAL_SECONDS,
    build_delivery_gate_json,
    build_delivery_gate_report,
    render_delivery_gate,
)
from devxkit.delivery.preflight import Verdict, build_delivery_preflight, render_delivery_preflight
from devxkit.output import JSON_OUTPUT_OPTION, echo_json

from .status import build_delivery_status_json, build_delivery_status_report, render_delivery_status

app = typer.Typer(
    help="Read-only exact-HEAD validation, CI and release readiness.",
    no_args_is_help=True,
)


@app.command("preflight")
def preflight_command(
    github: Annotated[
        bool, typer.Option("--github", help="Read GitHub account, permission and branch evidence.")
    ] = False,
    as_json: JSON_OUTPUT_OPTION = False,
) -> None:
    """Check Git identity and delivery prerequisites with redacted evidence."""
    report = build_delivery_preflight(Path.cwd(), query_github=github)
    if as_json:
        echo_json(asdict(report), sort_keys=True)
    else:
        typer.echo(render_delivery_preflight(report))
    if report.verdict != Verdict.PASS:
        raise typer.Exit(code=1 if report.verdict == Verdict.HOLD else 2)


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


@app.command("gate")
def gate_command(
    pr: Annotated[
        int | None,
        typer.Option("--pr", help="Exact PR number to report on (read-only)."),
    ] = None,
    branch: Annotated[
        str | None,
        typer.Option("--branch", help="Resolve the open PR of this branch (default: current)."),
    ] = None,
    sentinel: Annotated[
        str,
        typer.Option(
            "--sentinel",
            help="Name of the post-merge canary check at the exact merged SHA.",
        ),
    ] = DEFAULT_SENTINEL_CHECK,
    release: Annotated[
        bool,
        typer.Option(
            "--release",
            help="Also report read-only release readiness for the declared version.",
        ),
    ] = False,
    wait: Annotated[
        bool,
        typer.Option(
            "--wait",
            help="Bounded read-only polling while required checks are pending.",
        ),
    ] = False,
    max_attempts: Annotated[
        int,
        typer.Option(
            "--max-attempts",
            min=MIN_ATTEMPTS,
            max=MAX_ATTEMPTS,
            help=f"Polling attempt budget (default {DEFAULT_MAX_ATTEMPTS}).",
        ),
    ] = DEFAULT_MAX_ATTEMPTS,
    interval: Annotated[
        float,
        typer.Option(
            "--interval",
            min=MIN_INTERVAL_SECONDS,
            max=MAX_INTERVAL_SECONDS,
            help="Seconds between polling attempts (default 30).",
        ),
    ] = 30.0,
    as_json: JSON_OUTPUT_OPTION = False,
) -> None:
    """Report exact-identity hosted-gate evidence without mutating anything.

    Binds required checks to the exact PR HEAD SHA and, for a merged PR, the
    post-merge sentinel to the exact merged SHA. Missing, pending, skipped or
    unreadable evidence yields HOLD, never PASS. Local CI receipts are context
    only. ``--wait`` polls read-only endpoints within the bounded attempt
    budget; an interrupted poll leaves nothing behind and re-running re-reads
    current state. PASS exits 0; HOLD exits 1.
    """
    try:
        report = build_delivery_gate_report(
            Path.cwd(),
            pr_number=pr,
            branch=branch,
            sentinel=sentinel,
            query_release=release,
            wait=wait,
            max_attempts=max_attempts,
            interval_seconds=interval,
        )
    except ValueError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=2) from error
    except KeyboardInterrupt:
        typer.echo(
            "HOLD: polling interrupted; evidence is incomplete and nothing was "
            "written. Re-run the gate to re-read current state.",
            err=True,
        )
        raise typer.Exit(code=1) from None
    if as_json:
        echo_json(build_delivery_gate_json(report), sort_keys=True)
        if report.verdict == "hold":
            raise typer.Exit(code=1)
        return
    typer.echo(render_delivery_gate(report), nl=False)
    if report.verdict == "hold":
        raise typer.Exit(code=1)
