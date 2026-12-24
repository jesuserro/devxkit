"""Typer commands for the Playwright local UI facade."""

from __future__ import annotations

import json
import os
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer

from ..output import JSON_OUTPUT_OPTION
from .doctor import build_doctor_report, format_doctor_human, format_doctor_json
from .probe import Reachability
from .resolve import format_resolve_json, format_resolve_report, resolve_target
from .runner import format_run_preamble, prepare_and_run
from .selection import select_runtime

app = typer.Typer(
    help=(
        "Prepare Docker-reachable Playwright targets and run playwright-docker "
        "without exposing WSL networking details to agents."
    ),
    no_args_is_help=True,
)


class Package(StrEnum):
    PLAYWRIGHT = "playwright"
    TEST = "@playwright/test"


@app.command("select")
def select_cmd(
    package: Annotated[Package, typer.Option(help="JS package imported by the test.")] = (
        Package.PLAYWRIGHT
    ),
    local_only: Annotated[
        bool, typer.Option(help="Skip Docker. Use for private or authenticated apps.")
    ] = False,
    package_path: Annotated[
        Path | None, typer.Option(help="Existing package directory for local fallback.")
    ] = None,
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """Select an existing runtime without downloads, a bridge, or an app test."""
    report = select_runtime(package.value, local_only=local_only, package_path=package_path)
    if json_output:
        typer.echo(json.dumps(report, indent=2))
    else:
        typer.echo(f"Runtime: {report['selected'] or 'unverified'} ({report['status']})")
        typer.echo(f"Project: {report['project']}")
        typer.echo(f"Docker: {json.dumps(report['docker'])}")
        for attempt in report["local"]:
            typer.echo(f"Local: {json.dumps(attempt)}")
        if "command_prefix" in report:
            typer.echo(f"Node command prefix: {json.dumps(report['command_prefix'])}")
        if "npm_cache" in report:
            typer.echo(f"npm cache: {report['npm_cache']}")
        typer.echo("Application test: not run")
    if report["selected"] is None:
        raise typer.Exit(1)


@app.command("resolve")
def resolve_cmd(
    url: Annotated[
        str,
        typer.Option("--url", help="Local application URL (e.g. http://127.0.0.1:8000)."),
    ],
    json_output: JSON_OUTPUT_OPTION = False,
    no_probe: Annotated[
        bool,
        typer.Option("--no-probe", help="Skip local HTTP/TCP reachability probe."),
    ] = False,
) -> None:
    """Describe reachability strategy. Does not allocate an ephemeral bridge port."""
    report = resolve_target(
        url,
        probe_host=not no_probe,
        existing_extra_args=os.environ.get("PLAYWRIGHT_DOCKER_EXTRA_ARGS"),
    )
    if json_output:
        typer.echo(format_resolve_json(report), nl=False)
    else:
        typer.echo(format_resolve_report(report))

    if report.tooling.get("docker") is None:
        raise typer.Exit(code=1)
    if report.host_reachability == Reachability.FAIL.value and not no_probe:
        raise typer.Exit(code=1)


@app.command("doctor")
def doctor_cmd(
    url: Annotated[
        str | None,
        typer.Option("--url", help="Optional local URL to include in the diagnosis."),
    ] = None,
    probe_docker: Annotated[
        bool,
        typer.Option(
            "--probe-docker",
            help="Attempt a short container fetch (requires Docker; may pull image).",
        ),
    ] = False,
    strict: Annotated[
        bool,
        typer.Option("--strict", help="Treat WARN conditions as FAIL (exit 1)."),
    ] = False,
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """Readiness checks for Docker, playwright-docker, and optional URL strategy."""
    report = build_doctor_report(url=url, probe_docker=probe_docker, strict=strict)
    if json_output:
        typer.echo(format_doctor_json(report), nl=False)
    else:
        stdout_lines, stderr_lines = format_doctor_human(report)
        for line in stdout_lines:
            typer.echo(line)
        for line in stderr_lines:
            typer.echo(line, err=True)
    if report.exit_code:
        raise typer.Exit(code=report.exit_code)


@app.command(
    "run",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
def run_cmd(
    ctx: typer.Context,
    url: Annotated[str, typer.Option("--url", help="Local application URL.")],
    skip_host_check: Annotated[
        bool,
        typer.Option("--skip-host-check", help="Do not require local URL HTTP reachability."),
    ] = False,
) -> None:
    """Run playwright-docker against a Docker-reachable target (owns loopback bridge)."""
    passthrough = list(ctx.args)
    if passthrough and passthrough[0] == "--":
        passthrough = passthrough[1:]
    if not passthrough:
        typer.echo(
            "ERROR: provide a playwright-docker command after -- "
            "(example: devxkit playwright run --url http://127.0.0.1:8000 -- npx playwright test)",
            err=True,
        )
        raise typer.Exit(code=2)

    try:
        result = prepare_and_run(
            url=url,
            playwright_argv=passthrough,
            require_host_up=not skip_host_check,
            on_plan=lambda plan: typer.echo(format_run_preamble(plan)),
        )
    except ValueError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(code=2) from None
    except RuntimeError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(code=1) from None

    if result.bridge_port_closed is False:
        typer.echo("WARN  loopback bridge port still appears open after cleanup", err=True)
    elif result.bridge_port_closed is True:
        typer.echo("OK    loopback bridge cleaned up")

    if result.exit_code:
        typer.echo(
            f"ERROR: playwright-docker command exited {result.exit_code} after host and "
            "container reachability checks passed; inspect browser/runtime output above",
            err=True,
        )
        raise typer.Exit(code=result.exit_code)
