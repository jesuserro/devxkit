"""``devxkit ci``: exact-revision local validation (local evidence, not hosted CI)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from devxkit.output import JSON_OUTPUT_OPTION, echo_json

from . import runner

app = typer.Typer(
    help="Exact-revision local validation runner; local PASS is not a hosted check.",
    no_args_is_help=True,
)

EvidenceOption = Annotated[
    Path | None,
    typer.Option(
        "--evidence-dir",
        help="Private base directory for evidence (default: XDG state dir, outside the worktree).",
    ),
]


def _refuse(reasons: list[str], as_json: bool) -> None:
    if as_json:
        echo_json(
            {
                "schema_version": runner.CI_SCHEMA_VERSION,
                "generator": runner.CI_GENERATOR,
                "kind": "local_ci_run",
                "result": "refused",
                "scope": "local",
                "hosted_checks": "not_evaluated",
                "executed": False,
                "reasons": reasons,
            },
            sort_keys=True,
        )
    else:
        typer.echo("devxkit ci: REFUSED (nothing was executed)")
        for reason in reasons:
            typer.echo(f"  - {reason}")
    raise typer.Exit(code=runner.EXIT_REFUSED)


@app.command("plan")
def plan_command(
    expected_head: Annotated[
        str | None, typer.Option("--expected-head", help="Full SHA to compare with HEAD.")
    ] = None,
    as_json: JSON_OUTPUT_OPTION = False,
) -> None:
    """Show what `ci run` would execute. Read-only; runs nothing, writes nothing."""
    try:
        ws = runner.inspect_workspace(Path.cwd(), expected_head)
    except runner.CiRefusal as error:
        _refuse(error.reasons, as_json)
        return
    if as_json:
        echo_json(runner.plan_json(ws, expected_head), sort_keys=True)
    else:
        typer.echo(f"devxkit ci plan: {ws.project_name or 'unknown project'}")
        typer.echo(f"HEAD {ws.head}  tree {ws.tree}")
        for step in ws.steps:
            typer.echo(f"  {step.index}. [{step.mode}] {step.command}")
        typer.echo("READY" if not ws.blockers else "NOT READY")
        for blocker in ws.blockers:
            typer.echo(f"  - {blocker}")
        typer.echo(runner.CLAIM)
    if ws.blockers:
        raise typer.Exit(code=1)


@app.command("run")
def run_command(
    expected_head: Annotated[
        str, typer.Option("--expected-head", help="Exact full commit SHA that must be HEAD.")
    ],
    timeout_seconds: Annotated[
        float, typer.Option("--timeout-seconds", help="Per-command timeout in seconds.")
    ] = runner.DEFAULT_TIMEOUT_SECONDS,
    evidence_dir: EvidenceOption = None,
    as_json: JSON_OUTPUT_OPTION = False,
) -> None:
    """Run the committed validation contract at the exact HEAD, stopping on first failure.

    Executes `[devxkit.agent.validation].commands` from the clean current worktree.
    Refuses (exit 2, nothing executed) on dirty tree, HEAD mismatch, or missing/invalid
    config. Exit: 0 pass, 1 failure/drift, 124 timeout. Logs stay in the private
    evidence directory; output here never includes raw logs.
    """
    try:
        report = runner.run_ci(
            Path.cwd(),
            expected_head,
            evidence_base=evidence_dir,
            timeout_seconds=timeout_seconds,
        )
    except runner.CiRefusal as error:
        _refuse(error.reasons, as_json)
        return
    except OSError as error:
        _refuse([f"evidence_error: {error.strerror or type(error).__name__}"], as_json)
        return
    if as_json:
        echo_json(report.as_json(), sort_keys=True)
    else:
        typer.echo(render_report(report.as_json()), nl=False)
    code = runner.exit_code_for(report)
    if code:
        raise typer.Exit(code=code)


@app.command("status")
def status_command(
    run_id: Annotated[
        str | None, typer.Option("--run-id", help="Specific run (default latest).")
    ] = None,
    evidence_dir: EvidenceOption = None,
    as_json: JSON_OUTPUT_OPTION = False,
) -> None:
    """Show the latest local CI evidence for this worktree (read-only).

    Exit 0 only for a complete local PASS; anything else exits 1. A local PASS
    is never a hosted GitHub check result.
    """
    try:
        ws = runner.inspect_workspace(Path.cwd())
    except runner.CiRefusal as error:
        _refuse(error.reasons, as_json)
        return
    payload, problem = runner.load_latest(ws.root, evidence_dir, run_id)
    if payload is None:
        out = {
            "schema_version": runner.CI_SCHEMA_VERSION,
            "generator": f"{runner.CI_GENERATOR} status",
            "kind": "local_ci_status",
            "found": False,
            "problem": problem,
            "scope": "local",
            "hosted_checks": "not_evaluated",
        }
        if as_json:
            echo_json(out, sort_keys=True)
        else:
            typer.echo(f"devxkit ci status: {problem}")
        raise typer.Exit(code=1)
    current = payload.get("head") == ws.head and payload.get("tree") == ws.tree
    out = {
        "schema_version": runner.CI_SCHEMA_VERSION,
        "generator": f"{runner.CI_GENERATOR} status",
        "kind": "local_ci_status",
        "found": True,
        "matches_current_head": current,
        "current_head": ws.head,
        "current_dirty": ws.dirty,
        "evidence": payload,
    }
    if as_json:
        echo_json(out, sort_keys=True)
    else:
        typer.echo(render_report(payload), nl=False)
        typer.echo(f"matches current HEAD: {'yes' if current else 'NO'}")
    ok = (
        payload.get("schema_version") == runner.CI_SCHEMA_VERSION
        and payload.get("state") == "complete"
        and payload.get("result") == "pass"
        and payload.get("final_head") == ws.head
        and payload.get("final_tree") == ws.tree
        and payload.get("config_sha256") == ws.config_sha256
        and current
        and not ws.blockers
    )
    if not ok:
        raise typer.Exit(code=1)


def render_report(data: dict) -> str:
    lines = [f"devxkit ci run {data.get('run_id', '?')}: {str(data.get('result')).upper()}"]
    lines.append(f"HEAD {data.get('head')}  tree {data.get('tree')}")
    for step in data.get("steps", []):
        duration = step.get("duration_seconds")
        timing = f", {duration:.1f}s" if isinstance(duration, int | float) else ""
        extra = f" - {step['reason']}" if step.get("reason") else ""
        lines.append(
            f"  {step['status'].upper():7} {step['command']} (exit {step.get('exit_code')}{timing})"
            f"{extra}"
        )
    lines.append(f"evidence: {data.get('evidence_dir')}")
    lines.append(str(data.get("claim")))
    return "\n".join(lines) + "\n"
