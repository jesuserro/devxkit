"""``devxkit ci``: exact-revision local validation (local evidence, not hosted CI)."""

from __future__ import annotations

from math import isfinite
from pathlib import Path
from typing import Annotated

import typer

from devxkit.output import JSON_OUTPUT_OPTION, echo_json

from . import recovery, runner
from .observe import DEFAULT_HISTORY, MAX_HISTORY, observe
from .selection import SelectionDecision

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
BaseOption = Annotated[
    str | None,
    typer.Option(
        "--base",
        help="Explicit full SHA of the selective diff base (requires --selective).",
    ),
]
MachineSlotOption = Annotated[
    bool,
    typer.Option("--machine-slot", help="Opt in to the shared same-user local CI host slot."),
]
RecoveryOption = Annotated[
    str | None,
    typer.Option("--recover-from", help="Preview recovery from an original full run ID."),
]
TreeEquivalentOption = Annotated[
    bool,
    typer.Option(
        "--tree-equivalent",
        help="Opt in to recovery from a sealed successful full run before a metadata-only amend.",
    ),
]
SelectiveOption = Annotated[
    bool,
    typer.Option(
        "--selective",
        help=(
            "Opt-in: run only the commands the committed impact contract selects for "
            "the base..head changed paths; any ambiguity runs the full gate instead."
        ),
    ),
]


ParallelOption = Annotated[
    bool,
    typer.Option("--parallel", help="Opt in to the committed full validation graph."),
]


def _refuse(reasons: list[str], as_json: bool, *, composite: bool = False) -> None:
    if as_json:
        echo_json(
            {
                "schema_version": runner.CI_SCHEMA_VERSION,
                "generator": runner.CI_GENERATOR,
                "kind": runner.CI_COMPOSITE_KIND if composite else "local_ci_run",
                **({"mode": "composite", "coverage": "incomplete"} if composite else {}),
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
    base: BaseOption = None,
    selective: SelectiveOption = False,
    parallel: ParallelOption = False,
    recover_from: RecoveryOption = None,
    tree_equivalent: TreeEquivalentOption = False,
    evidence_dir: EvidenceOption = None,
    as_json: JSON_OUTPUT_OPTION = False,
) -> None:
    """Preview sequential, bounded parallel, or recovery execution (read-only)."""
    try:
        ws = runner.inspect_workspace(Path.cwd(), expected_head)
        graph = runner.parallel_graph(
            ws,
            parallel,
            incompatible=selective
            or base is not None
            or recover_from is not None
            or tree_equivalent,
        )
    except runner.CiRefusal as error:
        _refuse(error.reasons, as_json)
        return
    if tree_equivalent and recover_from is None:
        _refuse(["tree_equivalent_requires_source: use --recover-from RUN_ID"], as_json)
        return
    if recover_from is not None:
        if expected_head is None or selective or base is not None:
            _refuse(["recovery plan requires --expected-head and the full contract"], as_json)
            return
        try:
            plan = recovery.plan(
                ws,
                evidence_dir,
                recover_from,
                runner._child_env()[0],
                tree_equivalent=tree_equivalent,
            )
        except runner.CiRefusal as error:
            _refuse(error.reasons, as_json)
            return
        data = plan.as_json(ws)
        if as_json:
            echo_json(runner.plan_json(ws, expected_head) | {"mode": "composite", "recovery": data})
        else:
            typer.echo(f"Recovery at {ws.head} from {recover_from} at {plan.source_head}")
            typer.echo(f"Reuse steps {data['reuse']}; execute steps {data['execute']}")
            typer.echo(plan.reason)
        return
    decision: SelectionDecision | None = None
    if selective or base is not None:
        if not selective:
            _refuse(["base_requires_selective: --base only applies to a --selective run"], as_json)
            return
        try:
            decision = runner.selective_decision(ws, base)
        except runner.CiRefusal as error:
            _refuse(error.reasons, as_json)
            return
    selection = decision.as_json() if decision is not None else None
    if as_json:
        echo_json(runner.plan_json(ws, expected_head, selection, graph=graph), sort_keys=True)
    else:
        typer.echo(f"devxkit ci plan: {ws.project_name or 'unknown project'}")
        typer.echo(f"HEAD {ws.head}  tree {ws.tree}")
        selected: set[int] | None = (
            set(decision.selected)
            if decision is not None and decision.mode == "selective"
            else None
        )
        if graph is not None:
            typer.echo(
                f"Parallel limit {graph.max_parallel}; groups {graph.groups}; "
                f"resources {graph.resources}"
            )
            for node in graph.steps:
                typer.echo(
                    f"  {node.index}. {node.id} needs {list(node.needs)}, "
                    f"group {node.group}, resources {list(node.resources)}"
                )
        for step in ws.steps:
            suffix = (
                "  [skipped by selection]"
                if selected is not None and step.index not in selected
                else ""
            )
            typer.echo(f"  {step.index}. [{step.mode}] {step.command}{suffix}")
        if decision is not None:
            if decision.mode == "selective":
                rules = ", ".join(decision.matched_rules) or "none"
                typer.echo(
                    f"selective: would run {list(decision.selected)} "
                    f"(matched: {rules}; {decision.changed_paths_count} changed paths)"
                )
            else:
                typer.echo("selective: FULL FALLBACK")
                for reason in decision.reasons:
                    typer.echo(f"  - {reason}")
        capability = recovery.capability(
            ws, parallel=graph is not None, selective=decision is not None
        )
        typer.echo(f"recovery: {capability['status']} ({capability['reason']})")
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
    base: BaseOption = None,
    selective: SelectiveOption = False,
    parallel: ParallelOption = False,
    machine_slot: MachineSlotOption = False,
    as_json: JSON_OUTPUT_OPTION = False,
) -> None:
    """Run exact-revision validation sequentially or with bounded parallelism.

    Executes `[devxkit.agent.validation].commands` from the clean current worktree.
    Refuses (exit 2, nothing executed) on dirty tree, HEAD mismatch, or missing/invalid
    config. With `--parallel`, run the committed full dependency graph with bounded
    concurrency. With `--selective --base SHA`, only the commands chosen by the committed
    impact contract for the base..head diff execute; ambiguity runs the full gate,
    and a selective PASS is recorded as `mode: selective`, never a full-gate PASS.
    Exit: 0 pass, 1 failure/drift, 124 timeout, 130 cancellation. Logs stay in the private
    evidence directory; output here never includes raw logs.
    """
    try:
        report = runner.run_ci(
            Path.cwd(),
            expected_head,
            evidence_base=evidence_dir,
            timeout_seconds=timeout_seconds,
            base=base,
            selective=selective,
            parallel=parallel,
            machine_slot=machine_slot,
        )
    except runner.CiRefusal as error:
        _refuse(error.reasons, as_json)
        return
    except OSError as error:
        reason = f"evidence_error: {error.strerror or type(error).__name__}"
        if parallel:
            if as_json:
                echo_json(
                    {
                        "schema_version": runner.CI_SCHEMA_VERSION,
                        "generator": runner.CI_GENERATOR,
                        "kind": "local_ci_run",
                        "scope": "local",
                        "hosted_checks": "not_evaluated",
                        "result": "incomplete",
                        "executed": None,
                        "reasons": [reason],
                    },
                    sort_keys=True,
                )
            else:
                typer.echo(f"devxkit ci: INCOMPLETE ({reason})")
            raise typer.Exit(code=runner.EXIT_FAIL) from error
        _refuse([reason], as_json)
        return
    if as_json:
        echo_json(report.as_json(), sort_keys=True)
    else:
        typer.echo(render_report(report.as_json()), nl=False)
    code = runner.exit_code_for(report)
    if code:
        raise typer.Exit(code=code)


@app.command("recover")
def recover_command(
    source_run_id: Annotated[str, typer.Argument(help="Original full run ID.")],
    expected_head: Annotated[
        str, typer.Option("--expected-head", help="Required exact commit SHA.")
    ],
    timeout_seconds: Annotated[
        float, typer.Option("--timeout-seconds")
    ] = runner.DEFAULT_TIMEOUT_SECONDS,
    evidence_dir: EvidenceOption = None,
    as_json: JSON_OUTPUT_OPTION = False,
    tree_equivalent: TreeEquivalentOption = False,
    machine_slot: MachineSlotOption = False,
) -> None:
    """Recover exact-SHA failures or use --tree-equivalent after a metadata-only amend.

    Exit 0 when the composite covers the full contract, 1 on failure or drift,
    2 on refusal, 124 on timeout, and 130 on cancellation. A completed composite is local coverage.
    """
    try:
        report = runner.run_ci(
            Path.cwd(),
            expected_head,
            evidence_base=evidence_dir,
            timeout_seconds=timeout_seconds,
            recover_from=source_run_id,
            tree_equivalent=tree_equivalent,
            machine_slot=machine_slot,
        )
    except runner.CiRefusal as error:
        _refuse(error.reasons, as_json, composite=True)
        return
    except OSError as error:
        _refuse(
            [f"evidence_error: {error.strerror or type(error).__name__}"], as_json, composite=True
        )
        return
    if as_json:
        echo_json(report.as_json(), sort_keys=True)
    else:
        typer.echo(render_report(report.as_json()), nl=False)
    if code := runner.exit_code_for(report):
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

    Exit 0 only for a complete local full-gate PASS at the current HEAD;
    selective and composite evidence always exit 1. A local PASS is never a hosted GitHub
    check result.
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
    # Legacy evidence (pre-v1.10) has no "mode" and is a full gate by construction.
    mode = payload.get("mode", "full")
    mode_recognized = mode in ("full", "selective") and payload.get("kind") == "local_ci_run"
    ok = (
        payload.get("schema_version") == runner.CI_SCHEMA_VERSION
        and payload.get("state") == "complete"
        and payload.get("result") == "pass"
        and mode_recognized
        and mode == "full"
        and payload.get("expected_head") == ws.head
        and payload.get("worktree") == str(ws.root)
        and payload.get("final_head") == ws.head
        and payload.get("final_tree") == ws.tree
        and payload.get("config_sha256") == ws.config_sha256
        and current
        and not ws.blockers
        and runner.verify_full_pass_steps(ws, payload)
    )
    out = {
        "schema_version": runner.CI_SCHEMA_VERSION,
        "generator": f"{runner.CI_GENERATOR} status",
        "kind": "local_ci_status",
        "found": True,
        "matches_current_head": current,
        "verified_local_pass": ok,
        "current_head": ws.head,
        "current_dirty": ws.dirty,
        "mode": mode,
        "full_gate": mode_recognized and mode == "full",
        "coverage": payload.get("coverage") if mode == "composite" else None,
        "evidence": payload,
    }
    if as_json:
        echo_json(out, sort_keys=True)
    else:
        typer.echo(render_report(payload), nl=False)
        typer.echo(f"verified local PASS: {'yes' if ok else 'NO'}")
        typer.echo(f"matches current HEAD: {'yes' if current else 'NO'}")
        if mode == "composite":
            typer.echo("coverage is historical")
        if mode == "selective":
            typer.echo("mode: selective evidence is NOT a full-gate PASS")
    if not ok:
        raise typer.Exit(code=1)


def render_report(data: dict) -> str:
    mode = data.get("mode", "full")
    headline = f"devxkit ci run {data.get('run_id', '?')}: {str(data.get('result')).upper()}"
    observation = data.get("observation") or {}
    if observation.get("execution") == "parallel":
        headline += "  (parallel full contract)"
    if observation.get("cleanup") == "unknown":
        headline += "  HOLD: process group cleanup unverified"
    if mode == "selective":
        headline += "  (selective; NOT a full-gate PASS)"
    if mode == "composite":
        headline += f"  (composite coverage: {data.get('coverage')})"
    lines = [headline]
    lines.append(f"HEAD {data.get('head')}  tree {data.get('tree')}")
    for step in data.get("steps", []):
        duration = step.get("duration_seconds")
        timing = f", {duration:.1f}s" if isinstance(duration, int | float) else ""
        extra = f" - {step['reason']}" if step.get("reason") else ""
        lines.append(
            f"  {step['status'].upper():7} {step['command']} (exit {step.get('exit_code')}{timing})"
            f"{extra}"
        )
    lineage = data.get("recovery")
    if isinstance(lineage, dict):
        lines.append(f"source run: {lineage.get('source_run_id')}")
        if lineage.get("tree_equivalent"):
            lines.append(
                f"source HEAD {lineage.get('source_head')}  tree {lineage.get('source_tree')}"
            )
        lines.append(f"recovery decision: {lineage.get('reason')}")
        if lineage.get("verification"):
            lines.append(str(lineage["verification"]))
    capability = data.get("recovery_capability")
    if isinstance(capability, dict) and capability.get("status"):
        lines.append(f"recovery: {capability.get('status')} ({capability.get('reason')})")
    selection = data.get("selection")
    if isinstance(selection, dict) and selection.get("requested"):
        if selection.get("mode") == "selective":
            rules = ", ".join(selection.get("matched_rules") or []) or "none"
            lines.append(
                f"selective: ran {selection.get('selected_commands')} "
                f"(matched: {rules}; {selection.get('changed_paths_count')} changed paths)"
            )
        else:
            lines.append("selective request fell back to the FULL gate:")
            for reason in (selection.get("reasons") or [])[:5]:
                lines.append(f"  - {reason}")
    lines.append(f"evidence: {data.get('evidence_dir')}")
    lines.append(str(data.get("claim")))
    return "\n".join(lines) + "\n"


@app.command("observe")
def observe_command(
    evidence_dir: EvidenceOption = None,
    limit: Annotated[int, typer.Option(min=1, max=MAX_HISTORY)] = DEFAULT_HISTORY,
    wall_budget_seconds: Annotated[float | None, typer.Option(min=0, max=1e12)] = None,
    step_budget_seconds: Annotated[float | None, typer.Option(min=0, max=1e12)] = None,
) -> None:
    """Emit the read-only versioned current, history and performance JSON view."""
    try:
        ws = runner.inspect_workspace(Path.cwd())
    except runner.CiRefusal as error:
        _refuse(error.reasons, True)
        return
    for budget in (wall_budget_seconds, step_budget_seconds):
        if budget is not None and not isfinite(budget):
            raise typer.BadParameter("budgets must be finite nonnegative seconds")
    echo_json(
        observe(ws, evidence_dir, limit, wall_budget_seconds, step_budget_seconds), sort_keys=True
    )
